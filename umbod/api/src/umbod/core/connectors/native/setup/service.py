from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum, auto
from functools import partial
from hashlib import sha256
from json import dumps
from typing import overload
from uuid import UUID, uuid4

from pydantic import ValidationError

from umbod.core.configuration.exceptions import ConnectorConfigurationError
from umbod.core.configuration.persistence.cipher import TextCipher
from umbod.core.connectors import downstream_setup_schema as downstream
from umbod.core.connectors.configuration_submission import ConfigurationInvalid, ConfigurationUnavailable, submit_configuration
from umbod.core.connectors.native.registry import ConnectorRegistry
from umbod.core.connectors.native.validation import (
    CheckedConfiguration, FreshCredentialsRequired, NativeCandidate, validate_candidate,
)
from umbod.core.connectors.native_setup_schema import (
    IDEMPOTENCY_KEY, PURGE_AT, SETUP_ID, SETUPS, Closed, Pending, Saved, SetupKey, SetupRecord, SetupRow,
)
from umbod.core.connectors.portable.setup import schema as portable
from umbod.core.connectors.setup import RETENTION_SECONDS, REVIEW_SECONDS, NeedsAttention, SetupFailure
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, DeleteQuery, Equals, Field, LessThan, PersistenceBusyError,
    PersistenceDecodingError, PersistenceOperationError, Query, TransactionMode, Unordered, UpsertCommand,
)

from .configuration import Snapshot, snapshot
from .models import (
    BrowserResult, NativeFreshCredentialsRequired, NativeInspection, NativePending, NativeReady, NativeResult,
    NativeReview,
)


class Action(Enum):
    INSPECT = auto()
    CANCEL = auto()


@dataclass(frozen=True, slots=True)
class Prepare:
    connector_id: str
    revision: str
    settings: dict[str, str] = field(repr=False)

    def fingerprint(self) -> str:
        data = dumps([self.connector_id, self.revision, self.settings], sort_keys=True)
        return sha256(data.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Review:
    cipher: TextCipher = field(repr=False)


@dataclass(frozen=True, slots=True)
class Approve:
    cipher: TextCipher = field(repr=False)
    checked: CheckedConfiguration


class RecheckStatus(Exception):
    pass


type Operation = Action | Prepare | Review | Approve
type Result = NativeResult | NativeReview


async def _save(session: DatabaseSession, row: SetupRow) -> None:
    await session.upsert(SETUPS, UpsertCommand(key=SetupKey(setup_id=row.setup_id), row=row))


async def _close(session: DatabaseSession, row: SetupRow, state: Closed, now: int) -> NeedsAttention:
    record = row.record.model_copy(update={"state": state})
    await _save(session, row.model_copy(update={"record": record, "purge_at": min(now + RETENTION_SECONDS, row.purge_at)}))
    return NeedsAttention(UUID(row.setup_id), datetime.fromtimestamp(record.expires_at, UTC), state.reason)


async def _browser(
    session: DatabaseSession, row: SetupRow, pending: Pending, current: Snapshot, operation: Review | Approve, now: int,
) -> BrowserResult:
    setup_id = UUID(row.setup_id)
    expires = datetime.fromtimestamp(row.record.expires_at, UTC)
    if isinstance(operation, Review):
        saved = await current.current(session, operation.cipher)
        if isinstance(saved, SetupFailure):
            return saved
        return NativeReview(
            setup_id, expires, current.connector_id, current.definition.metadata.display_name,
            current.inspection.fields, current.public_settings(saved) | pending.settings, current.inspection.configuration_saved,
        )
    revision = await current.install(session, operation.cipher, operation.checked)
    if not isinstance(revision, str):
        return revision
    record = row.record.model_copy(update={"state": Saved(kind="saved"), "revision": revision})
    await _save(session, row.model_copy(update={"record": record, "purge_at": now + RETENTION_SECONDS}))
    return NativeReady(setup_id, expires, current.connector_id)


class NativeSetupService:
    def __init__(
        self, database: Database, registry: ConnectorRegistry, *, clock: Callable[[], datetime],
        credential_encryption_available: bool,
    ) -> None:
        self._database = database
        self._registry = registry
        self._snapshot = partial(snapshot, registry=registry, credential_encryption_available=credential_encryption_available)
        self._clock = clock

    async def inspect(self, connector_id: str) -> NativeInspection | SetupFailure:
        try:
            async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
                current = await self._snapshot(session, connector_id=connector_id)
                return current if isinstance(current, SetupFailure) else current.inspection
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            return SetupFailure("unavailable")

    async def prepare(
        self, connector_id: str, expected_revision: str, settings: dict[str, str], idempotency_key: UUID,
    ) -> NativeResult:
        return await self._run(IDEMPOTENCY_KEY, idempotency_key, Prepare(connector_id, expected_revision, settings))

    async def status_by_id(self, setup_id: UUID) -> NativeResult:
        return await self._run(SETUP_ID, setup_id, Action.INSPECT)

    async def status_by_key(self, idempotency_key: UUID) -> NativeResult:
        return await self._run(IDEMPOTENCY_KEY, idempotency_key, Action.INSPECT)

    async def cancel(self, setup_id: UUID) -> NativeResult:
        return await self._run(SETUP_ID, setup_id, Action.CANCEL)

    async def browser_review(self, setup_id: UUID, cipher: TextCipher) -> BrowserResult:
        return await self._run(SETUP_ID, setup_id, Review(cipher))

    async def approve(
        self, setup_id: UUID, settings: dict[str, str], cipher: TextCipher,
    ) -> BrowserResult | NativeFreshCredentialsRequired:
        async def commit(checked: CheckedConfiguration) -> BrowserResult:
            return await self._run(SETUP_ID, setup_id, Approve(cipher, checked))

        try:
            return await submit_configuration(
                prepare=partial(self._approval_candidate, setup_id, settings, cipher),
                validate=partial(validate_candidate, self._registry),
                commit=commit,
            )
        except RecheckStatus:
            status = await self.status_by_id(setup_id)
            return SetupFailure("ineligible") if isinstance(status, NativePending) else status
        except FreshCredentialsRequired:
            return NativeFreshCredentialsRequired()
        except (ConfigurationInvalid, ValidationError):
            return SetupFailure("configuration_failed")
        except (ConfigurationUnavailable, PersistenceBusyError, PersistenceDecodingError,
                PersistenceOperationError, ConnectorConfigurationError):
            return SetupFailure("unavailable")

    async def _approval_candidate(
        self, setup_id: UUID, settings: dict[str, str], cipher: TextCipher,
    ) -> NativeCandidate:
        async with self._database.read_session() as session:
            row = await session.find_one(SETUPS, Query(Equals(SETUP_ID, str(setup_id)), AllFields(), Unordered()))
            if row is None or not isinstance(row.record.state, Pending) or self._clock().timestamp() >= row.record.expires_at:
                raise RecheckStatus()
            current = await self._snapshot(session, connector_id=row.record.connector_id)
            if isinstance(current, SetupFailure) or current.inspection.revision != row.record.revision:
                raise RecheckStatus()
            saved = await current.current(session, cipher)
            if isinstance(saved, SetupFailure):
                raise RecheckStatus()
        return current.candidate(saved, settings)

    @overload
    async def _run(self, column: Field[SetupRow, str], key: UUID, operation: Action | Prepare) -> NativeResult: ...

    @overload
    async def _run(self, column: Field[SetupRow, str], key: UUID, operation: Review | Approve) -> BrowserResult: ...

    async def _run(self, column: Field[SetupRow, str], key: UUID, operation: Operation) -> Result:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                now = int(self._clock().timestamp())
                await session.delete(SETUPS, DeleteQuery(LessThan(PURGE_AT, now + 1)))
                row = await session.find_one(SETUPS, Query(Equals(column, str(key)), AllFields(), Unordered()))
                if row is None:
                    if isinstance(operation, Prepare):
                        return await self._prepare(session, key, operation, now)
                    return SetupFailure("not_found")
                if isinstance(operation, Prepare) and operation.fingerprint() != row.record.fingerprint:
                    return SetupFailure("idempotency_conflict")
                return await self._resolve(session, row, operation, now)
        except (PersistenceBusyError, PersistenceDecodingError, ConnectorConfigurationError, ValidationError):
            return SetupFailure("unavailable")
        except PersistenceOperationError:
            return SetupFailure("unavailable" if operation is Action.INSPECT else "write_unconfirmed")

    async def _prepare(
        self, session: DatabaseSession, key: UUID, command: Prepare, now: int,
    ) -> NativeResult:
        server = await session.find_one(downstream.SETUPS, Query(
            Equals(downstream.IDEMPOTENCY_KEY, str(key)), AllFields(), Unordered(),
        ))
        binding = await session.find_one(portable.SETUPS, Query(
            Equals(portable.IDEMPOTENCY_KEY, str(key)), AllFields(), Unordered(),
        ))
        if (server and server.purge_at > now) or (binding and binding.purge_at > now):
            return SetupFailure("idempotency_conflict")
        current = await self._snapshot(session, connector_id=command.connector_id)
        if isinstance(current, SetupFailure):
            return current
        if current.inspection.revision != command.revision:
            return SetupFailure("ineligible")
        settings = current.proposal(command.settings)
        if isinstance(settings, SetupFailure):
            return settings
        setup_id = uuid4()
        expires = now + REVIEW_SECONDS
        await _save(session, SetupRow(
            setup_id=str(setup_id), idempotency_key=str(key), purge_at=expires + RETENTION_SECONDS,
            record=SetupRecord(
                connector_id=command.connector_id, revision=command.revision, fingerprint=command.fingerprint(),
                expires_at=expires, state=Pending(kind="pending", settings=settings),
            ),
        ))
        return NativePending(setup_id, datetime.fromtimestamp(expires, UTC), command.connector_id)

    async def _resolve(self, session: DatabaseSession, row: SetupRow, operation: Operation, now: int) -> Result:
        record = row.record
        setup_id = UUID(row.setup_id)
        expires = datetime.fromtimestamp(record.expires_at, UTC)
        if isinstance(record.state, Closed):
            return NeedsAttention(setup_id, expires, record.state.reason)
        if isinstance(record.state, Pending):
            if now >= record.expires_at:
                return await _close(session, row, Closed(kind="closed", reason="expired"), now)
            if operation is Action.CANCEL:
                return await _close(session, row, Closed(kind="closed", reason="cancelled"), now)
        current = await self._snapshot(session, connector_id=record.connector_id)
        if isinstance(current, SetupFailure):
            if current.code == "unavailable":
                return current
            return await _close(session, row, Closed(kind="closed", reason="connector_unavailable"), now)
        if record.revision != current.inspection.revision:
            return await _close(session, row, Closed(kind="closed", reason="configuration_changed"), now)
        if isinstance(record.state, Saved):
            return NativeReady(setup_id, expires, record.connector_id)
        if isinstance(operation, (Review, Approve)):
            return await _browser(session, row, record.state, current, operation, now)
        return NativePending(setup_id, expires, record.connector_id)
