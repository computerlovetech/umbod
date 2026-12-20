from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum, auto
from typing import cast
from uuid import UUID, uuid4

from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.connectors import downstream_setup_schema as downstream
from umbod.core.connectors.configuration_submission import ConfigurationInvalid, submit_configuration
from umbod.core.connectors.native_setup_schema import native_key_in_use
from umbod.core.connectors.setup import RETENTION_SECONDS, REVIEW_SECONDS, SetupReceipt, utc_now
from umbod.core.identity.portable import portable_permission_id
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, DeleteQuery, Field, LessThan, Query,
    PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, ReadSession, TransactionMode,
    Unordered, UpsertCommand,
)
from umbod.core.publishing.stores.schema import (
    PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_PROJECTION, PUBLICATION_STATE_TABLE,
)
from umbod.core.system_settings.store import portable_authoring_disabled_in_session

from ..queries import matches_text
from ..managed.catalog import check_configuration
from ..managed.administration import PortableRuntimeConflict, PortableRuntimeUnavailable
from ..managed.catalog_models import CheckedSettings, SavedConfiguration, StaleConfiguration
from ..managed.catalog_store import KeepSettings
from ..managed.configuration import RejectedSettings, SettingsCheck, prepare_settings, validate_settings
from ..managed.configuration_schema import UnsupportedManagedConfiguration, pinned_configuration_fields
from ..managed.pinned_source import PinnedPortableSourceUnavailable, read_managed_connector
from ..managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from ..managed.readiness_store import (
    configuration_exists, configuration_generation, configuration_values, install_configuration,
)
from ..managed.target_readiness import TargetReport
from .models import AttentionReason, BindingInput, NeedsAttention, PrepareSetup, Ready, SetupFailure, SetupResult, TargetProposal, TargetReview, WaitingForUser
from .ports import BindingUnavailable
from .targets import SetupSnapshot, SetupTargets
from .schema import (
    IDEMPOTENCY_KEY, PURGE_AT, SETUP_ID, SETUPS, Closed, Pending, PendingTarget, Saved, SetupKey, SetupRecord, SetupRow, version_key,
)


class _Action(Enum):
    REVIEW = auto()
    INSPECT = auto()
    CANCEL = auto()


@dataclass(frozen=True, slots=True)
class _Approval:
    bindings: dict[TargetRef, BindingInput] = field(repr=False)
    checked: CheckedSettings | KeepSettings


type _Operation = _Action | PrepareSetup | _Approval


async def is_published(session: ReadSession, connector_id: UUID) -> bool:
    row = await session.find_one(PUBLICATION_STATE_TABLE, Query(
        matches_text(PUBLICATION_STATE_CONNECTOR_ID, portable_permission_id(connector_id)),
        PUBLICATION_STATE_PROJECTION, Unordered(),
    ))
    return row is not None and row.published


async def _save(session: DatabaseSession, row: SetupRow) -> None:
    await session.upsert(SETUPS, UpsertCommand(key=SetupKey(setup_id=row.setup_id), row=row))


def _close(row: SetupRow, state: Closed | Saved, now: int) -> SetupRow:
    return SetupRow(
        setup_id=row.setup_id, idempotency_key=row.idempotency_key,
        purge_at=min(row.purge_at, now + RETENTION_SECONDS),
        record=row.record.model_copy(update={"state": state}),
    )


class PortableSetupService:
    def __init__(
        self, database: Database, targets: SetupTargets[TargetProposal, PendingTarget, TargetReview, BindingInput],
        *, clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._targets = targets
        self._clock = clock

    def _fingerprint(self, command: PrepareSetup) -> str:
        return self._targets.fingerprint(
            command.connector_id, command.expected_active_revision_id, command.targets, command.configuration,
        )

    async def prepare(self, command: PrepareSetup) -> SetupResult:
        try:
            normalized = self._targets.normalize(command.targets)
        except ValueError:
            return SetupFailure("ineligible")
        request = replace(command, targets=normalized, configuration=dict(command.configuration))
        return await self._run(IDEMPOTENCY_KEY, command.idempotency_key, request)

    async def status_by_key(self, idempotency_key: UUID) -> SetupResult:
        return await self._run(IDEMPOTENCY_KEY, idempotency_key, _Action.INSPECT)

    async def receipt_by_id(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.INSPECT)

    async def status_by_id(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.REVIEW)

    async def approve(
        self, setup_id: UUID, bindings: dict[TargetRef, BindingInput], configuration: dict[str, str],
        check_runtime: SettingsCheck,
    ) -> SetupResult:
        review = await self.status_by_id(setup_id)
        if not isinstance(review, WaitingForUser):
            return review
        approved = deepcopy(bindings)
        if not self._targets.accepts(review.targets, approved):
            return SetupFailure("ineligible")

        async def prepare() -> SavedConfiguration | KeepSettings:
            settings = prepare_settings(review.configuration_fields, configuration)
            return settings if review.needs_configuration else KeepSettings.UNCHANGED

        async def validate(candidate: SavedConfiguration | KeepSettings) -> CheckedSettings | KeepSettings:
            return await validate_settings(review.connector_id, review.active_revision_id, candidate, check_runtime)

        async def commit(checked: CheckedSettings | KeepSettings) -> SetupResult:
            return await self._run(SETUP_ID, setup_id, _Approval(approved, checked))

        try:
            return await submit_configuration(prepare=prepare, validate=validate, commit=commit)
        except (ConfigurationInvalid, RejectedSettings):
            return SetupFailure("configuration_failed")
        except StaleConfiguration:
            return NeedsAttention(setup_id, review.expires_at, "revision_changed")
        except ManagedConnectorNotFound:
            return NeedsAttention(setup_id, review.expires_at, "connector_unavailable")
        except (ManagedCatalogUnavailable, PortableRuntimeConflict, PortableRuntimeUnavailable):
            return SetupFailure("unavailable")

    async def cancel(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.CANCEL)

    async def _run(self, field: Field[SetupRow, str], key: UUID, operation: _Operation) -> SetupResult:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                if await portable_authoring_disabled_in_session(session):
                    return SetupFailure("not_found")
                now = int(self._clock().timestamp())
                expired = cast(LessThan[SetupRow, object], LessThan(PURGE_AT, now + 1))
                await session.delete(SETUPS, DeleteQuery(expired))
                row = await session.find_one(SETUPS, Query[SetupRow, SetupRow](matches_text(field, str(key)), AllFields(), Unordered()))
                if row is None:
                    if not isinstance(operation, PrepareSetup):
                        return SetupFailure("not_found")
                    return await self._prepare(session, operation, now)
                if isinstance(operation, PrepareSetup) and row.record.fingerprint != self._fingerprint(operation):
                    return SetupFailure("idempotency_conflict")
                return await self._resolve(session, row, operation, now)
        except (PersistenceBusyError, PersistenceDecodingError, PinnedPortableSourceUnavailable, UnsupportedManagedConfiguration):
            return SetupFailure("unavailable")
        except (PersistenceOperationError, BindingUnavailable):
            return SetupFailure("unavailable" if operation in (_Action.INSPECT, _Action.REVIEW) else "write_unconfirmed")

    async def _prepare(self, session: DatabaseSession, command: PrepareSetup, now: int) -> SetupResult:
        existing = await session.find_one(downstream.SETUPS, Query[downstream.ReviewRow, downstream.ReviewRow](
            matches_text(downstream.IDEMPOTENCY_KEY, str(command.idempotency_key)), AllFields(), Unordered(),
        ))
        if (existing and existing.purge_at > now) or await native_key_in_use(session, command.idempotency_key, now):
            return SetupFailure("idempotency_conflict")
        pending = Pending(
            kind="pending", configuration=command.configuration,
            targets=await self._targets.capture(session, command.connector_id, command.expected_active_revision_id, command.targets),
            configuration_generation=await configuration_generation(session, command.connector_id),
        )
        row = SetupRow(
            setup_id=str(uuid4()), idempotency_key=str(command.idempotency_key),
            purge_at=now + REVIEW_SECONDS + RETENTION_SECONDS,
            record=SetupRecord(
                connector_id=command.connector_id, revision_id=command.expected_active_revision_id,
                fingerprint=self._fingerprint(command), expires_at=now + REVIEW_SECONDS, state=pending,
            ),
        )
        status = await self._current(session, row, now)
        if not isinstance(status, WaitingForUser):
            return SetupFailure("ineligible")
        if not status.targets and not status.configuration_fields:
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
        if not self._targets.accepts(current.targets, operation.bindings):
            return SetupFailure("ineligible")
        return await self._commit(session, row, current, operation, now)

    async def _commit(
        self, session: DatabaseSession, row: SetupRow, current: WaitingForUser, approval: _Approval, now: int,
    ) -> SetupResult:
        snapshot = await self._targets.read(session, current.connector_id, current.active_revision_id)
        if isinstance(snapshot, str):
            return NeedsAttention(current.setup_id, current.expires_at, snapshot)
        if isinstance(approval.checked, CheckedSettings):
            if approval.checked.connector_id != current.connector_id or approval.checked.revision_id != current.active_revision_id:
                return NeedsAttention(current.setup_id, current.expires_at, "configuration_changed")
            generation = await install_configuration(session, approval.checked)
        else:
            generation = await configuration_generation(session, current.connector_id)
        versions = await self._targets.install(session, current.connector_id, snapshot, current.targets, approval.bindings)
        saved = Saved(kind="saved", versions={version_key(ref): value for ref, value in versions.items()}, configuration_generation=generation)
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
            snapshot = await self._targets.read(session, connector_id, record.revision_id)
        except ManagedConnectorNotFound:
            return stop("connector_unavailable")
        if isinstance(snapshot, str):
            return stop(snapshot)
        if isinstance(state, Saved):
            return await _saved_status(session, SetupReceipt(setup_id, expires_at), connector_id, snapshot, state)
        targets = await self._targets.review(session, connector_id, snapshot, state.targets)
        if isinstance(targets, str):
            return stop(targets)
        if await configuration_generation(session, connector_id) != state.configuration_generation:
            return stop("configuration_changed")
        connector = await read_managed_connector(session, connector_id)
        edit = bool(state.configuration) or not targets or not await configuration_exists(session, connector_id)
        return WaitingForUser(
            setup_id, expires_at, connector_id, connector.display_name, snapshot.revision_id, targets,
            edit, pinned_configuration_fields(connector.configuration_schema_json) if edit else (),
            dict(state.configuration),
        )


async def saved_setup_matches(
    session: ReadSession, connector_id: UUID, setup_id: UUID, expected_revision_id: UUID,
    report: TargetReport,
) -> bool:
    if not report.snapshots or any(item.active_revision_id != expected_revision_id for item in report.snapshots.values()):
        return False
    snapshot = SetupSnapshot(expected_revision_id, report.snapshots)
    if await portable_authoring_disabled_in_session(session):
        return False
    row = await session.find_one(SETUPS, Query[SetupRow, SetupRow](matches_text(SETUP_ID, str(setup_id)), AllFields(), Unordered()))
    if row is None or row.record.expires_at <= int(utc_now().timestamp()):
        return False
    record = row.record
    if record.connector_id != connector_id or record.revision_id != expected_revision_id or not isinstance(record.state, Saved):
        return False
    if record.state.versions.keys() != {version_key(ref) for ref in snapshot.versions}:
        return False
    receipt = SetupReceipt(setup_id, datetime.fromtimestamp(record.expires_at, UTC))
    return isinstance(await _saved_status(session, receipt, connector_id, snapshot, record.state), Ready)


async def _saved_status(
    session: ReadSession, receipt: SetupReceipt, connector_id: UUID, snapshot: SetupSnapshot, state: Saved,
) -> Ready | NeedsAttention | SetupFailure:
    configured = {
        version_key(TargetRef(kind, name)): binding
        for kind, item in snapshot.bindings.items() for name, binding in item.configured.items()
    }
    for target_id, version in state.versions.items():
        binding = configured.get(target_id)
        if not binding or binding.version != version:
            return NeedsAttention(receipt.setup_id, receipt.expires_at, "binding_changed")
    if state.configuration_generation != await configuration_generation(session, connector_id):
        return NeedsAttention(receipt.setup_id, receipt.expires_at, "configuration_changed")
    if any(not configured[target_id].available for target_id in state.versions):
        return SetupFailure("unavailable")
    return Ready(receipt.setup_id, receipt.expires_at, connector_id, snapshot.revision_id)
