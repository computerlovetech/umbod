from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum, auto
from uuid import UUID, uuid4

from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.connectors import downstream_setup_schema as downstream
from umbod.core.connectors.configuration_submission import ConfigurationInvalid
from umbod.core.connectors.setup import RETENTION_SECONDS, REVIEW_SECONDS, SetupReceipt, utc_now
from umbod.core.connectors.setup_queries import find_setup, key_in_use, purge_setups
from umbod.core.persistence import (
    Database, DatabaseSession, Field, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError, ReadSession, TransactionMode, UpsertCommand,
)
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.core.system_settings.store import sdk_authoring_disabled_in_session

from ..settings import SettingValue
from ..installed.models import InstalledOrigin, InstalledOriginUnavailable
from ..installed.queries import connector_origin
from ..managed.catalog import check_configuration
from ..managed.administration import SdkRuntimeConflict, SdkRuntimeUnavailable
from ..managed.catalog_models import SavedConfiguration, StaleConfiguration
from ..managed.catalog_store import KeepSettings
from ..managed.configuration import (
    CheckedCandidate, CommitGuard, ConfigurationAccessDenied, PreparedConfiguration, RejectedSettings,
    SettingsCheck, apply_reviewed_configuration_in_session, prepare_configuration_in_session, prepare_settings, validate_candidate,
)
from ..managed.configuration_evidence import ConfigurationEvidence, read_configuration_evidence
from ..managed.configuration_schema import UnsupportedManagedConfiguration
from ..managed.http_authentication import SdkHttpAuthenticationError
from ..managed.pinned_source import PinnedSdkSourceUnavailable
from ..managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from ..managed.target_readiness import TargetReadiness, TargetReport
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
    row: SetupRow = field(repr=False)
    prepared: PreparedConfiguration
    checked: CheckedCandidate
    guard: CommitGuard = field(repr=False)


type _Operation = _Action | PrepareSetup | _Approval
_UNAVAILABLE = (
    PersistenceBusyError, PersistenceDecodingError, PinnedSdkSourceUnavailable, UnsupportedManagedConfiguration,
    ManagedCatalogUnavailable, SettingsStorageUnavailable, BindingUnavailable, SdkHttpAuthenticationError,
)


class _Expired(Exception):
    pass


async def _save(session: DatabaseSession, row: SetupRow) -> None:
    await session.upsert(SETUPS, UpsertCommand(key=SetupKey(setup_id=row.setup_id), row=row))


def _close(row: SetupRow, state: Closed | Saved, now: int) -> SetupRow:
    return SetupRow(
        setup_id=row.setup_id, idempotency_key=row.idempotency_key,
        purge_at=min(row.purge_at, now + RETENTION_SECONDS),
        record=row.record.model_copy(update={"state": state}),
    )


async def _setup_allowed(session: ReadSession, connector_id: UUID, *, authoring: bool) -> bool:
    origin = await connector_origin(session, connector_id)
    if isinstance(origin, InstalledOrigin):
        return origin.selected
    return authoring and not await sdk_authoring_disabled_in_session(session)


async def installed_setup(database: Database, setup_id: UUID) -> bool:
    async with database.read_session() as session:
        row = await find_setup(session, SETUPS, SETUP_ID, setup_id)
        if row is None:
            return False
        try:
            return await _setup_allowed(session, row.record.connector_id, authoring=False)
        except InstalledOriginUnavailable:
            return False


class SdkSetupService:
    def __init__(
        self, database: Database, targets: SetupTargets[TargetProposal, PendingTarget, TargetReview, BindingInput],
        readiness: TargetReadiness, *, clock: Callable[[], datetime], authoring: Callable[[], Awaitable[bool]],
    ) -> None:
        self._readiness = readiness
        self._database = database
        self._targets = targets
        self._clock = clock
        self._authoring = authoring

    def _fingerprint(self, command: PrepareSetup) -> str:
        return self._targets.fingerprint(
            command.connector_id, command.expected_active_revision_id, command.targets, command.configuration,
        )

    async def prepare(self, command: PrepareSetup) -> SetupResult:
        try:
            normalized = self._targets.normalize(command.targets)
        except ValueError:
            return SetupFailure("ineligible")
        request = replace(command, targets=normalized, configuration=deepcopy(command.configuration))
        return await self._run(IDEMPOTENCY_KEY, command.idempotency_key, request)

    async def status_by_key(self, idempotency_key: UUID) -> SetupResult:
        return await self._run(IDEMPOTENCY_KEY, idempotency_key, _Action.INSPECT)

    async def receipt_by_id(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.INSPECT)

    async def status_by_id(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.REVIEW)

    async def approve(
        self, setup_id: UUID, bindings: dict[TargetRef, BindingInput], configuration: dict[str, SettingValue],
        check_runtime: SettingsCheck, *, guard: CommitGuard,
    ) -> SetupResult:
        approved = deepcopy(bindings)
        values = dict(configuration)
        try:
            authoring = await self._authoring()
            async with self._database.read_session() as session:
                if not await guard(session):
                    return SetupFailure("not_found")
                row = await find_setup(session, SETUPS, SETUP_ID, setup_id)
                if row is None or not await _setup_allowed(session, row.record.connector_id, authoring=authoring):
                    return SetupFailure("not_found")
                review = await self._current(session, row, int(self._clock().timestamp()), private=True)
                if not isinstance(review, WaitingForUser):
                    return review
                if not isinstance(row.record.state, Pending) or not self._targets.accepts(review.targets, approved):
                    return SetupFailure("ineligible")
                snapshot = await self._targets.read(session, review.connector_id, review.active_revision_id)
                if isinstance(snapshot, str):
                    return NeedsAttention(setup_id, review.expires_at, snapshot)
                prepare_settings(review.configuration_fields, values)
                prepared = await prepare_configuration_in_session(
                    session, review.connector_id, values if review.needs_configuration else KeepSettings.UNCHANGED,
                    expected_revision=row.record.state.expected_revision, expected_active_revision_id=review.active_revision_id,
                    changes=self._targets.changes(snapshot, approved), targets=self._readiness,
                )
            try:
                checked = await validate_candidate(prepared, check_runtime)
            except TimeoutError:
                return SetupFailure("unavailable")
            return await self._run(SETUP_ID, setup_id, _Approval(row, prepared, checked, guard))
        except (ConfigurationInvalid, RejectedSettings):
            return SetupFailure("configuration_failed")
        except (StaleConfiguration, ManagedConnectorNotFound, _Expired):
            return await self.receipt_by_id(setup_id)
        except (ConfigurationAccessDenied, InstalledOriginUnavailable):
            return SetupFailure("not_found")
        except (*_UNAVAILABLE, PersistenceOperationError, SdkRuntimeConflict, SdkRuntimeUnavailable):
            return SetupFailure("unavailable")

    async def cancel(self, setup_id: UUID) -> SetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.CANCEL)

    async def _run(self, field: Field[SetupRow, str], key: UUID, operation: _Operation) -> SetupResult:
        try:
            authoring = await self._authoring()
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                if isinstance(operation, _Approval) and not await operation.guard(session):
                    return SetupFailure("not_found")
                now = int(self._clock().timestamp())
                await purge_setups(session, SETUPS, PURGE_AT, now)
                row = await find_setup(session, SETUPS, field, key)
                if row is None:
                    if not isinstance(operation, PrepareSetup):
                        return SetupFailure("not_found")
                    if not await _setup_allowed(session, operation.connector_id, authoring=authoring):
                        return SetupFailure("not_found")
                    return await self._prepare(session, operation, now)
                if not await _setup_allowed(session, row.record.connector_id, authoring=authoring):
                    return SetupFailure("not_found")
                if isinstance(operation, PrepareSetup) and row.record.fingerprint != self._fingerprint(operation):
                    return SetupFailure("idempotency_conflict")
                return await self._resolve(session, row, operation, now)
        except InstalledOriginUnavailable:
            return SetupFailure("ineligible" if isinstance(operation, PrepareSetup) and authoring else "not_found")
        except ManagedConnectorNotFound:
            return SetupFailure("ineligible" if isinstance(operation, PrepareSetup) else "not_found")
        except _UNAVAILABLE:
            return SetupFailure("unavailable")
        except PersistenceOperationError:
            return SetupFailure("unavailable" if operation in (_Action.INSPECT, _Action.REVIEW) else "write_unconfirmed")

    async def _prepare(self, session: DatabaseSession, command: PrepareSetup, now: int) -> SetupResult:
        key = command.idempotency_key
        if await key_in_use(session, downstream.SETUPS, downstream.IDEMPOTENCY_KEY, key, now):
            return SetupFailure("idempotency_conflict")
        evidence = await read_configuration_evidence(session, command.connector_id)
        supplied = command.configuration is not KeepSettings.UNCHANGED
        suggestions = command.configuration if isinstance(command.configuration, dict) else {}
        if not command.targets and not supplied and not evidence.current.fields:
            return SetupFailure("ineligible")
        fields = tuple(field for field in evidence.current.fields if field.name in suggestions)
        if not isinstance(check_configuration(fields, suggestions), SavedConfiguration):
            return SetupFailure("ineligible")
        pending = Pending(
            kind="pending", configuration=suggestions, edit_settings=supplied or not command.targets,
            targets=await self._targets.capture(session, command.connector_id, command.expected_active_revision_id, command.targets),
            expected_revision=evidence.current.revision,
        )
        row = SetupRow(
            setup_id=str(uuid4()), idempotency_key=str(command.idempotency_key),
            purge_at=now + REVIEW_SECONDS + RETENTION_SECONDS,
            record=SetupRecord(
                connector_id=command.connector_id, revision_id=command.expected_active_revision_id,
                fingerprint=self._fingerprint(command), expires_at=now + REVIEW_SECONDS, state=pending,
            ),
        )
        status = await self._current(session, row, now, private=False)
        if not isinstance(status, WaitingForUser):
            return SetupFailure("ineligible")
        await _save(session, row)
        return status

    async def _resolve(
        self, session: DatabaseSession, row: SetupRow, operation: _Operation, now: int,
    ) -> SetupResult:
        current = await self._current(session, row, now, private=operation is _Action.REVIEW)
        if isinstance(current, NeedsAttention) and not isinstance(row.record.state, Closed):
            await _save(session, _close(row, Closed(kind="closed", reason=current.reason), now))
        if not isinstance(current, WaitingForUser):
            return current
        if operation is _Action.CANCEL:
            await _save(session, _close(row, Closed(kind="closed", reason="cancelled"), now))
            return NeedsAttention(current.setup_id, current.expires_at, "cancelled")
        if not isinstance(operation, _Approval):
            return current
        if row.model_dump_json() != operation.row.model_dump_json():
            return NeedsAttention(current.setup_id, current.expires_at, "configuration_changed")

        async def current_access(transaction: ReadSession) -> bool:
            allowed = await operation.guard(transaction)
            if int(self._clock().timestamp()) >= row.record.expires_at:
                raise _Expired()
            return allowed

        committed = await apply_reviewed_configuration_in_session(
            session, operation.prepared, operation.checked, guard=current_access,
        )
        saved = Saved(
            kind="saved", versions={version_key(ref): value for ref, value in committed.versions.items()},
            configuration_generation=committed.generation, first_publication=not current.published,
        )
        await _save(session, _close(row, saved, now))
        return Ready(current.setup_id, current.expires_at, current.connector_id, current.active_revision_id, current.published)

    async def _current(self, session: ReadSession, row: SetupRow, now: int, *, private: bool) -> SetupResult:
        record = row.record
        state = record.state
        setup_id = UUID(row.setup_id)
        expires_at = datetime.fromtimestamp(record.expires_at, UTC)

        def stop(reason: AttentionReason) -> NeedsAttention:
            return NeedsAttention(setup_id, expires_at, reason)

        if isinstance(state, Closed):
            return stop(state.reason)
        connector_id = record.connector_id
        if isinstance(state, Pending) and now >= record.expires_at:
            return stop("expired")
        try:
            evidence = await read_configuration_evidence(session, connector_id)
            snapshot = await self._targets.read(session, connector_id, record.revision_id)
        except ManagedConnectorNotFound:
            return stop("connector_unavailable")
        if isinstance(snapshot, str):
            return stop(snapshot)
        if isinstance(state, Saved):
            return _saved_status(SetupReceipt(setup_id, expires_at), evidence, snapshot, state)
        targets = await self._targets.review(session, connector_id, snapshot, state.targets)
        if isinstance(targets, str):
            return stop(targets)
        current = evidence.current
        if current.revision != state.expected_revision:
            return stop("configuration_changed")
        fields = current.fields if state.edit_settings else ()
        values = dict(state.configuration)
        if private and state.edit_settings and isinstance(current.configuration, SavedConfiguration):
            saved = current.configuration.values
            fields = tuple(replace(item, required=True) if item.name in saved else item for item in fields)
            values = saved | values
        return WaitingForUser(
            setup_id, expires_at, connector_id, current.connector.name, snapshot.revision_id, targets,
            state.edit_settings, fields, values, evidence.published,
        )


async def saved_setup_matches(
    session: ReadSession, connector_id: UUID, setup_id: UUID, expected_revision_id: UUID,
    report: TargetReport,
) -> bool:
    if not report.snapshots or any(item.active_revision_id != expected_revision_id for item in report.snapshots.values()):
        return False
    snapshot = SetupSnapshot(expected_revision_id, report.snapshots)
    try:
        if not await _setup_allowed(session, connector_id, authoring=True):
            return False
    except InstalledOriginUnavailable:
        return False
    row = await find_setup(session, SETUPS, SETUP_ID, setup_id)
    if row is None or row.record.expires_at <= int(utc_now().timestamp()):
        return False
    record = row.record
    if record.connector_id != connector_id or record.revision_id != expected_revision_id or not isinstance(record.state, Saved):
        return False
    if not record.state.first_publication:
        return False
    receipt = SetupReceipt(setup_id, datetime.fromtimestamp(record.expires_at, UTC))
    evidence = await read_configuration_evidence(session, connector_id)
    return isinstance(_saved_status(receipt, evidence, snapshot, record.state), Ready)


def _saved_status(
    receipt: SetupReceipt, evidence: ConfigurationEvidence, snapshot: SetupSnapshot, state: Saved,
) -> Ready | NeedsAttention | SetupFailure:
    configured = {
        version_key(TargetRef(kind, name)): binding
        for kind, item in snapshot.bindings.items() for name, binding in item.configured.items()
    }
    if configured.keys() != state.versions.keys():
        return NeedsAttention(receipt.setup_id, receipt.expires_at, "binding_changed")
    for target_id, version in state.versions.items():
        binding = configured.get(target_id)
        if not binding or binding.version != version:
            return NeedsAttention(receipt.setup_id, receipt.expires_at, "binding_changed")
    if state.configuration_generation != evidence.current.generation:
        return NeedsAttention(receipt.setup_id, receipt.expires_at, "configuration_changed")
    if any(not configured[target_id].available for target_id in state.versions):
        return SetupFailure("unavailable")
    return Ready(receipt.setup_id, receipt.expires_at, evidence.current.connector.connector_id, snapshot.revision_id, evidence.published)
