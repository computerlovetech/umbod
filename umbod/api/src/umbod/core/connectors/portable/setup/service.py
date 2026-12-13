from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum, auto
from hashlib import sha256
from json import dumps
from uuid import UUID, uuid4

from umbod.core.connectors import downstream_setup_schema as downstream
from umbod.core.connectors.setup import RETENTION_SECONDS, REVIEW_SECONDS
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
from ..managed.configuration_schema import UnsupportedManagedConfiguration, pinned_configuration_fields
from ..managed.http_authentication import (
    PortableHttpAuthentication, PortableHttpAuthenticationError, PortableHttpAuthenticationMetadata,
)
from ..managed.pinned_source import PinnedPortableSourceUnavailable, read_managed_connector
from ..managed.ports import ManagedConnectorNotFound
from ..managed.readiness_store import configuration_exists, install_checked_configuration
from ..managed.schema import (
    GENERATION_CONNECTOR, GENERATION_REVISION, GENERATION_TARGET, HTTP_BINDING_GENERATIONS, ManagedHttpTargetKey,
)
from .models import (
    AttentionReason, NeedsAttention, PrepareHttpSetup, Ready, SetupFailure, SetupResult, WaitingForUser,
)
from .ports import SetupBindings
from .schema import (
    IDEMPOTENCY_KEY, PURGE_AT, SETUP_ID, SETUPS, Closed, Pending, Saved, SetupKey, SetupRecord, SetupRow,
)



class _Action(Enum):
    INSPECT = auto()
    CANCEL = auto()


@dataclass(frozen=True, slots=True)
class _Approval:
    authentication: PortableHttpAuthentication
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


def _target(command: PrepareHttpSetup) -> ManagedHttpTargetKey:
    return ManagedHttpTargetKey(
        connector_id=str(command.connector_id), revision_id=str(command.expected_active_revision_id),
        target_id=command.target_id,
    )


def _proposal(command: PrepareHttpSetup) -> PortableHttpAuthenticationMetadata:
    return PortableHttpAuthenticationMetadata(origin=command.origin, authentication_type=command.authentication_type)


def _fingerprint(command: PrepareHttpSetup) -> str:
    proposal = _target(command).model_dump_json() + _proposal(command).model_dump_json()
    if command.configuration:
        proposal += dumps(command.configuration, sort_keys=True)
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
        return await self._run(IDEMPOTENCY_KEY, command.idempotency_key, replace(command, configuration=dict(command.configuration)))

    async def status_by_key(self, idempotency_key: UUID) -> SetupResult:
        return await self._run(IDEMPOTENCY_KEY, idempotency_key, _Action.INSPECT)

    async def status_by_id(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.INSPECT)

    async def approve(
        self, setup_id: UUID, authentication: PortableHttpAuthentication, configuration: dict[str, str],
        check_runtime: Callable[[UUID, dict[str, str]], Awaitable[bool]],
    ) -> SetupResult:
        review = await self.status_by_id(setup_id)
        if not isinstance(review, WaitingForUser):
            return review
        checked = check_configuration(review.configuration_fields, configuration)
        if not isinstance(checked, SavedConfiguration):
            return SetupFailure("configuration_failed")
        if review.needs_configuration and not await check_runtime(review.connector_id, dict(checked.values)):
            return SetupFailure("configuration_failed")
        approval = _Approval(authentication, checked if review.needs_configuration else UnsavedConfiguration.NOT_SAVED)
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
            return SetupFailure("unavailable" if operation is _Action.INSPECT else "write_unconfirmed")

    async def _prepare(self, session: DatabaseSession, command: PrepareHttpSetup, now: int) -> SetupResult:
        existing = await session.find_one(downstream.SETUPS, Query(
            Equals(downstream.IDEMPOTENCY_KEY, str(command.idempotency_key)), AllFields(), Unordered(),
        ))
        if existing and existing.purge_at > now:
            return SetupFailure("idempotency_conflict")
        target = _target(command)
        pending = Pending(
            kind="pending", generation=await _generation(session, target), proposal=_proposal(command),
            configuration=command.configuration,
        )
        row = SetupRow(
            setup_id=str(uuid4()), idempotency_key=str(command.idempotency_key),
            purge_at=now + REVIEW_SECONDS + RETENTION_SECONDS,
            record=SetupRecord(
                target=target, fingerprint=_fingerprint(command), expires_at=now + REVIEW_SECONDS, state=pending,
            ),
        )
        status = await self._current(session, row, now)
        if not isinstance(status, WaitingForUser):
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
        if isinstance(operation, _Action | PrepareHttpSetup):
            return current
        if current.needs_configuration:
            if not isinstance(operation.checked, SavedConfiguration):
                return SetupFailure("unavailable")
            if not await install_checked_configuration(session, current.connector_id, operation.checked.values):
                return SetupFailure("configuration_failed")
        elif isinstance(operation.checked, SavedConfiguration) and operation.checked.values:
            return SetupFailure("configuration_failed")
        version = await self._bindings.save_in_session(session, row.record.target, operation.authentication)
        await _save(session, _close(row, Saved(kind="saved", version=version), now))
        return Ready(current.setup_id, current.expires_at, current.connector_id)

    async def _current(self, session: ReadSession, row: SetupRow, now: int) -> SetupResult:
        record = row.record
        state = record.state
        setup_id = UUID(row.setup_id)
        expires_at = datetime.fromtimestamp(record.expires_at, UTC)

        def stop(reason: AttentionReason) -> NeedsAttention:
            return NeedsAttention(setup_id, expires_at, reason)

        if isinstance(state, Closed):
            return stop(state.reason)
        connector_id = UUID(record.target.connector_id)
        if isinstance(state, Pending):
            if now >= record.expires_at:
                return stop("expired")
            if await is_published(session, connector_id):
                return stop("connector_unavailable")
        try:
            snapshot = await self._bindings.read_in_session(session, connector_id)
        except ManagedConnectorNotFound:
            return stop("connector_unavailable")
        if str(snapshot.active_revision_id) != record.target.revision_id:
            return stop("revision_changed")
        target_id = record.target.target_id
        declarations = {target.target_id: target for target in snapshot.targets}
        if target_id not in declarations:
            return stop("connector_unavailable")
        if isinstance(state, Saved):
            binding = snapshot.configured.get(target_id)
            if not binding or binding.version != state.version:
                return stop("binding_changed")
            if not binding.available:
                return SetupFailure("unavailable")
            return Ready(setup_id, expires_at, connector_id)
        if target_id in snapshot.configured or await _generation(session, record.target) != state.generation:
            return stop("binding_changed")
        connector = await read_managed_connector(session, connector_id)
        missing = not await configuration_exists(session, connector_id)
        return WaitingForUser(
            setup_id, expires_at, connector_id, connector.display_name, snapshot.active_revision_id,
            target_id, declarations[target_id].description, state.proposal.origin, state.proposal.authentication_type,
            missing, pinned_configuration_fields(connector.configuration_schema_json) if missing else (),
            dict(state.configuration) if missing else {},
        )
