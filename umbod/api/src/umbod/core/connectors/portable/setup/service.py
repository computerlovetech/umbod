from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum, auto
from hashlib import sha256
from json import dumps
from uuid import UUID, uuid4

from pydantic import ValidationError

from umbod.core.connectors import downstream_setup_schema as downstream
from umbod.core.connectors.native_setup_schema import native_key_in_use
from umbod.core.connectors.setup import RETENTION_SECONDS, REVIEW_SECONDS, SetupReceipt, utc_now
from umbod.core.identity.portable import portable_permission_id
from umbod.core.persistence import (
    AllFields, AllOf, Database, DatabaseSession, DeleteQuery, Equals, Field, LessThan, Query,
    PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, ReadSession, TransactionMode,
    Unordered, UpsertCommand,
)
from umbod.core.publishing.stores.schema import (
    PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_PROJECTION, PUBLICATION_STATE_TABLE,
)
from umbod.core.system_settings.store import portable_authoring_disabled_in_session

from ..managed.catalog import check_configuration
from ..managed.catalog_models import SavedConfiguration, UnsavedConfiguration
from ..managed.configuration_schema import MAX_HTTP_TARGETS, UnsupportedManagedConfiguration, pinned_configuration_fields
from ..managed.http_authentication import (
    PortableHttpAuthentication, PortableHttpAuthenticationError,
    PortableHttpAuthenticationSnapshot, accepts_authentication, accepts_credentials,
)
from ..managed.pinned_source import PinnedPortableSourceUnavailable, read_managed_connector
from ..managed.ports import ManagedConnectorNotFound
from ..managed.readiness_store import (
    configuration_exists, configuration_generation, configuration_values, install_checked_configuration,
)
from ..managed.schema import (
    GENERATION_CONNECTOR, GENERATION_REVISION, GENERATION_TARGET, HTTP_BINDING_GENERATIONS, ManagedHttpTargetKey,
)
from .models import (
    AttentionReason, HttpTargetProposal, HttpTargetReview, NeedsAttention, PrepareHttpSetup, ProposedAuthentication, Ready, SetupFailure, SetupResult, WaitingForUser,
)
from .ports import SetupBindings
from .schema import (
    IDEMPOTENCY_KEY, PURGE_AT, SETUP_ID, SETUPS, Closed, Pending, PendingTarget, Saved, SetupKey, SetupRecord, SetupRow,
)


class _Action(Enum):
    REVIEW = auto()
    INSPECT = auto()
    CANCEL = auto()


@dataclass(frozen=True, slots=True)
class _Approval:
    authentications: dict[str, PortableHttpAuthentication]
    checked: SavedConfiguration | UnsavedConfiguration


type _Operation = _Action | PrepareHttpSetup | _Approval


async def _generation(session: ReadSession, target: ManagedHttpTargetKey) -> str:
    row = await session.find_one(HTTP_BINDING_GENERATIONS, Query(AllOf((
        Equals(GENERATION_CONNECTOR, target.connector_id),
        Equals(GENERATION_REVISION, target.revision_id),
        Equals(GENERATION_TARGET, target.target_id),
    )), AllFields(), Unordered()))
    return row.generation if row else "initial"


async def is_published(session: ReadSession, connector_id: UUID) -> bool:
    row = await session.find_one(PUBLICATION_STATE_TABLE, Query(
        Equals(PUBLICATION_STATE_CONNECTOR_ID, portable_permission_id(connector_id)),
        PUBLICATION_STATE_PROJECTION, Unordered(),
    ))
    return row is not None and row.published


def _target(connector_id: UUID, revision_id: UUID, target_id: str) -> ManagedHttpTargetKey:
    return ManagedHttpTargetKey(connector_id=str(connector_id), revision_id=str(revision_id), target_id=target_id)


def _proposal(target: HttpTargetProposal) -> ProposedAuthentication:
    return ProposedAuthentication(origin=target.origin, authentication_type=target.authentication_type)


def _fingerprint(command: PrepareHttpSetup) -> str:
    if len(command.http_targets) == 1 and command.http_targets[0].action == "configure":
        target = command.http_targets[0]
        key = _target(command.connector_id, command.expected_active_revision_id, target.target_id)
        proposal = key.model_dump_json() + _proposal(target).model_dump_json()
        if command.configuration:
            proposal += dumps(command.configuration, sort_keys=True)
    else:
        targets = {item.target_id: (item.action, _proposal(item).model_dump()) for item in command.http_targets}
        proposal = dumps([
            str(command.connector_id), str(command.expected_active_revision_id), targets, command.configuration,
        ], sort_keys=True)
    return sha256(proposal.encode()).hexdigest()


async def _save(session: DatabaseSession, row: SetupRow) -> None:
    await session.upsert(SETUPS, UpsertCommand(key=SetupKey(setup_id=row.setup_id), row=row))


def _close(row: SetupRow, state: Closed | Saved, now: int) -> SetupRow:
    return SetupRow(
        setup_id=row.setup_id, idempotency_key=row.idempotency_key,
        purge_at=min(row.purge_at, now + RETENTION_SECONDS),
        record=row.record.model_copy(update={"state": state}),
    )


class HttpSetupService:
    def __init__(
        self, database: Database, http_store: SetupBindings, *, clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._bindings = http_store
        self._clock = clock

    async def prepare(self, command: PrepareHttpSetup) -> SetupResult:
        targets = command.http_targets
        if len(targets) > MAX_HTTP_TARGETS or len({item.target_id for item in targets}) != len(targets):
            return SetupFailure("ineligible")
        if any(item.action not in ("configure", "replace") for item in targets):
            return SetupFailure("ineligible")
        try:
            normalized = tuple(replace(item, origin=_proposal(item).origin) for item in targets)
        except ValidationError:
            return SetupFailure("ineligible")
        request = replace(command, http_targets=normalized, configuration=dict(command.configuration))
        return await self._run(IDEMPOTENCY_KEY, command.idempotency_key, request)

    async def status_by_key(self, idempotency_key: UUID) -> SetupResult:
        return await self._run(IDEMPOTENCY_KEY, idempotency_key, _Action.INSPECT)

    async def receipt_by_id(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.INSPECT)

    async def status_by_id(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.REVIEW)

    async def approve(
        self, setup_id: UUID, authentications: dict[str, PortableHttpAuthentication], configuration: dict[str, str],
        check_runtime: Callable[[UUID, dict[str, str]], Awaitable[bool]],
    ) -> SetupResult:
        review = await self.status_by_id(setup_id)
        if not isinstance(review, WaitingForUser):
            return review
        approved = dict(authentications)
        if approved.keys() != {item.target_id for item in review.http_targets}:
            return SetupFailure("ineligible")
        if any(not accepts_credentials(item, approved[item.target_id]) for item in review.http_targets):
            return SetupFailure("ineligible")
        checked = check_configuration(review.configuration_fields, configuration)
        if not isinstance(checked, SavedConfiguration):
            return SetupFailure("configuration_failed")
        if review.needs_configuration and not await check_runtime(review.connector_id, dict(checked.values)):
            return SetupFailure("configuration_failed")
        approval = _Approval(approved, checked if review.needs_configuration else UnsavedConfiguration.NOT_SAVED)
        return await self._run(SETUP_ID, setup_id, approval)

    async def cancel(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.CANCEL)

    async def _run(self, field: Field[SetupRow, str], key: UUID, operation: _Operation) -> SetupResult:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                if await portable_authoring_disabled_in_session(session):
                    return SetupFailure("not_found")
                now = int(self._clock().timestamp())
                await session.delete(SETUPS, DeleteQuery(LessThan(PURGE_AT, now + 1)))
                row = await session.find_one(SETUPS, Query(Equals(field, str(key)), AllFields(), Unordered()))
                if row is None:
                    if not isinstance(operation, PrepareHttpSetup):
                        return SetupFailure("not_found")
                    return await self._prepare(session, operation, now)
                if isinstance(operation, PrepareHttpSetup) and row.record.fingerprint != _fingerprint(operation):
                    return SetupFailure("idempotency_conflict")
                return await self._resolve(session, row, operation, now)
        except (PersistenceBusyError, PersistenceDecodingError, PinnedPortableSourceUnavailable, UnsupportedManagedConfiguration):
            return SetupFailure("unavailable")
        except (PersistenceOperationError, PortableHttpAuthenticationError):
            return SetupFailure("unavailable" if operation in (_Action.INSPECT, _Action.REVIEW) else "write_unconfirmed")

    async def _prepare(self, session: DatabaseSession, command: PrepareHttpSetup, now: int) -> SetupResult:
        existing = await session.find_one(downstream.SETUPS, Query(
            Equals(downstream.IDEMPOTENCY_KEY, str(command.idempotency_key)), AllFields(), Unordered(),
        ))
        if (existing and existing.purge_at > now) or await native_key_in_use(session, command.idempotency_key, now):
            return SetupFailure("idempotency_conflict")
        targets = []
        for item in command.http_targets:
            key = _target(command.connector_id, command.expected_active_revision_id, item.target_id)
            targets.append(PendingTarget(
                target_id=item.target_id,
                origin=item.origin, authentication_type=item.authentication_type, action=item.action,
                generation=await _generation(session, key),
            ))
        pending = Pending(
            kind="pending", targets=tuple(targets), configuration=command.configuration,
            configuration_generation=await configuration_generation(session, command.connector_id),
        )
        row = SetupRow(
            setup_id=str(uuid4()), idempotency_key=str(command.idempotency_key),
            purge_at=now + REVIEW_SECONDS + RETENTION_SECONDS,
            record=SetupRecord(
                connector_id=command.connector_id, revision_id=command.expected_active_revision_id,
                fingerprint=_fingerprint(command), expires_at=now + REVIEW_SECONDS, state=pending,
            ),
        )
        status = await self._current(session, row, now)
        if not isinstance(status, WaitingForUser):
            return SetupFailure("ineligible")
        if not status.http_targets and not status.configuration_fields:
            return SetupFailure("ineligible")
        supplied = tuple(field for field in status.configuration_fields if field.name in command.configuration)
        if not isinstance(check_configuration(supplied, command.configuration), SavedConfiguration):
            return SetupFailure("ineligible")
        await _save(session, row)
        return status

    async def _resolve(
        self, session: DatabaseSession, row: SetupRow, operation: _Operation, now: int,
    ) -> SetupResult:
        current = await self._current(session, row, now)
        if isinstance(current, NeedsAttention) and not isinstance(row.record.state, Closed):
            await _save(session, _close(row, Closed(kind="closed", reason=current.reason), now))
        if not isinstance(current, WaitingForUser):
            return current
        if operation is _Action.CANCEL:
            await _save(session, _close(row, Closed(kind="closed", reason="cancelled"), now))
            return NeedsAttention(current.setup_id, current.expires_at, "cancelled")
        if operation is _Action.REVIEW and current.needs_configuration:
            saved = await configuration_values(session, current.connector_id)
            fields = tuple(
                replace(field, required=True) if field.name in saved else field
                for field in current.configuration_fields
            )
            return replace(current, configuration_fields=fields, configuration=saved | current.configuration)
        if not isinstance(operation, _Approval):
            return current
        return await self._commit(session, row, current, operation, now)

    async def _commit(
        self, session: DatabaseSession, row: SetupRow, current: WaitingForUser, approval: _Approval, now: int,
    ) -> Ready:
        if isinstance(approval.checked, SavedConfiguration):
            generation = str(await install_checked_configuration(session, current.connector_id, approval.checked.values))
        else:
            generation = await configuration_generation(session, current.connector_id)
        snapshot = await self._bindings.read_in_session(session, current.connector_id)
        versions = {name: binding.version for name, binding in snapshot.configured.items()}
        for item in current.http_targets:
            key = _target(current.connector_id, current.active_revision_id, item.target_id)
            versions[item.target_id] = await self._bindings.save_in_session(
                session, key, approval.authentications[item.target_id], item,
            )
        saved = Saved(kind="saved", versions=versions, configuration_generation=generation)
        await _save(session, _close(row, saved, now))
        return Ready(current.setup_id, current.expires_at, current.connector_id, current.active_revision_id)

    async def _current(self, session: ReadSession, row: SetupRow, now: int) -> SetupResult:
        record = row.record
        state = record.state
        setup_id = UUID(row.setup_id)
        expires_at = datetime.fromtimestamp(record.expires_at, UTC)

        def stop(reason: AttentionReason) -> NeedsAttention:
            return NeedsAttention(setup_id, expires_at, reason)

        if isinstance(state, Closed):
            return stop(state.reason)
        connector_id = record.connector_id
        if isinstance(state, Pending):
            if now >= record.expires_at:
                return stop("expired")
            if await is_published(session, connector_id):
                return stop("connector_unavailable")
        try:
            snapshot = await self._bindings.read_in_session(session, connector_id)
        except ManagedConnectorNotFound:
            return stop("connector_unavailable")
        if snapshot.active_revision_id != record.revision_id:
            return stop("revision_changed")
        if isinstance(state, Saved):
            return await _saved_status(session, SetupReceipt(setup_id, expires_at), connector_id, snapshot, state)
        targets = await _review_targets(session, connector_id, snapshot, state)
        if isinstance(targets, str):
            return stop(targets)
        if await configuration_generation(session, connector_id) != state.configuration_generation:
            return stop("configuration_changed")
        connector = await read_managed_connector(session, connector_id)
        edit = bool(state.configuration) or not targets or not await configuration_exists(session, connector_id)
        return WaitingForUser(
            setup_id, expires_at, connector_id, connector.display_name, snapshot.active_revision_id, targets,
            edit, pinned_configuration_fields(connector.configuration_schema_json) if edit else (),
            dict(state.configuration),
        )


async def saved_setup_matches(
    session: ReadSession, connector_id: UUID, setup_id: UUID, expected_revision_id: UUID,
    snapshot: PortableHttpAuthenticationSnapshot,
) -> bool:
    if snapshot.active_revision_id != expected_revision_id or await portable_authoring_disabled_in_session(session):
        return False
    row = await session.find_one(SETUPS, Query(Equals(SETUP_ID, str(setup_id)), AllFields(), Unordered()))
    if row is None or row.record.expires_at <= int(utc_now().timestamp()):
        return False
    record = row.record
    if record.connector_id != connector_id or record.revision_id != expected_revision_id or not isinstance(record.state, Saved):
        return False
    if record.state.versions.keys() != snapshot.configured.keys():
        return False
    receipt = SetupReceipt(setup_id, datetime.fromtimestamp(record.expires_at, UTC))
    return isinstance(await _saved_status(session, receipt, connector_id, snapshot, record.state), Ready)


async def _saved_status(
    session: ReadSession, receipt: SetupReceipt, connector_id: UUID, snapshot: PortableHttpAuthenticationSnapshot, state: Saved,
) -> Ready | NeedsAttention | SetupFailure:
    for target_id, version in state.versions.items():
        binding = snapshot.configured.get(target_id)
        if not binding or binding.version != version:
            return NeedsAttention(receipt.setup_id, receipt.expires_at, "binding_changed")
    if state.configuration_generation != await configuration_generation(session, connector_id):
        return NeedsAttention(receipt.setup_id, receipt.expires_at, "configuration_changed")
    if any(not snapshot.configured[target_id].available for target_id in state.versions):
        return SetupFailure("unavailable")
    return Ready(receipt.setup_id, receipt.expires_at, connector_id, snapshot.active_revision_id)


async def _review_targets(
    session: ReadSession, connector_id: UUID, snapshot: PortableHttpAuthenticationSnapshot, state: Pending,
) -> tuple[HttpTargetReview, ...] | AttentionReason:
    declarations = {target.target_id: target for target in snapshot.targets}
    reviews = []
    for item in state.targets:
        target_id = item.target_id
        if target_id not in declarations or not accepts_authentication(declarations[target_id], item.authentication_type):
            return "connector_unavailable"
        if (target_id in snapshot.configured) != (item.action == "replace"):
            return "binding_changed"
        key = _target(connector_id, snapshot.active_revision_id, target_id)
        if await _generation(session, key) != item.generation:
            return "binding_changed"
        reviews.append(HttpTargetReview(
            **declarations[target_id].model_dump(),
            origin=item.origin, authentication_type=item.authentication_type, action=item.action,
        ))
    return tuple(reviews)
