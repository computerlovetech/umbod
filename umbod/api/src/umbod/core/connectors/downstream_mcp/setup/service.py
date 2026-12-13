from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum, auto
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError

from umbod.core.connectors.downstream_setup_schema import (
    IDEMPOTENCY_KEY, PURGE_AT, SETUP_ID, SETUPS, Closed, Proposal, Registration, ReviewKey, ReviewRecord, ReviewRow,
)
from umbod.core.connectors.native_setup_schema import native_key_in_use
from umbod.core.connectors.setup import RETENTION_SECONDS, REVIEW_SECONDS, SetupFailure, utc_now
from umbod.core.connectors.portable.setup import schema as portable
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, DeleteQuery, Equals, Field, LessThan, NoFilter, PersistenceBusyError,
    PersistenceDecodingError, PersistenceOperationError, Query, TransactionMode, Unordered, UpsertCommand,
)

from ..models import ConnectorDefinition
from ..stores.schema import CONNECTOR_DEFINITION_PUBLIC_PATH, CONNECTOR_DEFINITION_TABLE
from .authentication import OAuthAuthentication, UnspecifiedAuthentication, allows_update, authentication_for
from .inspection import snapshot_in_session
from .models import (
    ClosedDownstreamSetup, DownstreamSetupConflict, DownstreamSetupEndpoint, DownstreamSetupName,
    DownstreamSetupResult, PendingDownstreamSetup, PrepareDownstreamSetup, RegisteredDownstreamSetup,
)

_ENDPOINT = TypeAdapter(DownstreamSetupEndpoint)
_NAME = TypeAdapter(DownstreamSetupName)


class _Action(Enum):
    INSPECT = auto()
    CANCEL = auto()
    REVIEW = auto()


def _query(field: Field[ReviewRow, str], key: UUID) -> Query:
    return Query(Equals(field, str(key)), AllFields(), Unordered())


async def _save(session: DatabaseSession, row: ReviewRow) -> None:
    await session.upsert(SETUPS, UpsertCommand(key=ReviewKey(setup_id=row.setup_id), row=row))


async def _finish(session: DatabaseSession, row: ReviewRow, state: Registration | Closed, now: int) -> None:
    await _save(session, ReviewRow(
        setup_id=row.setup_id, idempotency_key=row.idempotency_key,
        purge_at=min(row.purge_at, now + RETENTION_SECONDS),
        record=row.record.model_copy(update={"state": state}),
    ))


async def register_setup_in_session(
    session: DatabaseSession, setup_id: UUID, connector_id: str, authorization_mode: Literal["personal", "shared"],
) -> None:
    row = await session.find_one(SETUPS, _query(SETUP_ID, setup_id))
    now = int(utc_now().timestamp())
    if not row or not isinstance(row.record.state, Proposal) or now >= row.record.expires_at:
        raise DownstreamSetupConflict
    if row.record.state.connector_id:
        raise DownstreamSetupConflict
    registration = Registration(kind="registered", connector_id=connector_id, authorization_mode=authorization_mode)
    await _finish(session, row, registration, now)


async def register_update_in_session(
    session: DatabaseSession, setup_id: UUID, definition: ConnectorDefinition, credential_replaced: bool,
) -> None:
    row = await session.find_one(SETUPS, _query(SETUP_ID, setup_id))
    now = int(utc_now().timestamp())
    if not row or not isinstance(row.record.state, Proposal) or now >= row.record.expires_at:
        raise DownstreamSetupConflict
    proposal = row.record.state
    snapshot = await snapshot_in_session(session, definition.connector_id)
    if isinstance(snapshot, SetupFailure) or snapshot.revision != proposal.expected_revision:
        raise DownstreamSetupConflict
    if not allows_update(proposal, snapshot.definition):
        raise DownstreamSetupConflict
    expected = proposal.authentication
    if isinstance(expected, UnspecifiedAuthentication):
        expected = authentication_for(snapshot.definition)
    if authentication_for(definition) != expected:
        raise DownstreamSetupConflict
    if proposal.credential_action == "preserve" and snapshot.definition.auth_type != "none":
        if credential_replaced or definition.endpoint_url != snapshot.definition.endpoint_url:
            raise DownstreamSetupConflict
    elif proposal.credential_action != "preserve" and not credential_replaced:
        raise DownstreamSetupConflict
    owner = await session.find_one(CONNECTOR_DEFINITION_TABLE, Query(
        Equals(CONNECTOR_DEFINITION_PUBLIC_PATH, definition.public_path), AllFields(), Unordered(),
    ))
    if owner and owner.connector_id != definition.connector_id:
        raise DownstreamSetupConflict
    await _finish(session, row, Registration(
        kind="registered", connector_id=definition.connector_id, authorization_mode="shared",
    ), now)


async def close_deleted_setups_in_session(session: DatabaseSession, connector_id: str) -> None:
    now = int(utc_now().timestamp())
    rows = await session.find_many(SETUPS, Query(NoFilter(), AllFields(), Unordered()))
    for row in rows:
        state = row.record.state
        if isinstance(state, (Registration, Proposal)) and state.connector_id == connector_id:
            await _finish(session, row, Closed(kind="closed", reason="deleted"), now)


async def _prepare(
    session: DatabaseSession, key: UUID, proposal: Proposal, fingerprint: str, now: int,
) -> ReviewRow | SetupFailure:
    existing = await session.find_one(portable.SETUPS, Query(
        Equals(portable.IDEMPOTENCY_KEY, str(key)), AllFields(), Unordered(),
    ))
    if (existing and existing.purge_at > now) or await native_key_in_use(session, key, now):
        return SetupFailure("idempotency_conflict")
    if proposal.connector_id:
        snapshot = await snapshot_in_session(session, proposal.connector_id)
        if isinstance(snapshot, SetupFailure):
            return snapshot
        if snapshot.revision != proposal.expected_revision or not allows_update(proposal, snapshot.definition):
            return SetupFailure("ineligible")
    elif isinstance(proposal.authentication, OAuthAuthentication) and proposal.authentication.authorization_mode != "personal":
        return SetupFailure("ineligible")
    elif proposal.expected_revision or proposal.credential_action != "preserve":
        return SetupFailure("ineligible")
    row = ReviewRow(
        setup_id=str(uuid4()), idempotency_key=str(key), purge_at=now + REVIEW_SECONDS + RETENTION_SECONDS,
        record=ReviewRecord(fingerprint=fingerprint, expires_at=now + REVIEW_SECONDS, state=proposal),
    )
    await _save(session, row)
    return row


async def _pending(
    session: DatabaseSession, proposal: Proposal, setup_id: UUID, expires_at: datetime, browser: bool,
) -> PendingDownstreamSetup | Closed | SetupFailure:
    pending = PendingDownstreamSetup(
        setup_id, expires_at, proposal.endpoint_url, proposal.display_name, proposal.capability_description,
        proposal.tool_name_prefix, proposal.public_path, proposal.authentication, proposal.credential_action,
        proposal.connector_id, False,
    )
    if not proposal.connector_id:
        return pending
    snapshot = await snapshot_in_session(session, proposal.connector_id)
    if isinstance(snapshot, SetupFailure):
        return Closed(kind="closed", reason="deleted") if snapshot.code == "not_found" else snapshot
    if snapshot.revision != proposal.expected_revision:
        return Closed(kind="closed", reason="configuration_changed")
    if not browser:
        return pending
    current = snapshot.definition
    authentication = proposal.authentication
    if isinstance(authentication, UnspecifiedAuthentication):
        authentication = authentication_for(current)
    return PendingDownstreamSetup(
        setup_id, expires_at, proposal.endpoint_url or current.endpoint_url, proposal.display_name or current.display_name,
        proposal.capability_description or current.capability_description, proposal.tool_name_prefix or current.tool_name_prefix,
        proposal.public_path or current.public_path, authentication, proposal.credential_action,
        proposal.connector_id, snapshot.credential_configured,
    )


async def _resolve(
    session: DatabaseSession, row: ReviewRow, operation: _Action | Proposal, now: int,
) -> DownstreamSetupResult:
    setup_id = UUID(row.setup_id)
    expires_at = datetime.fromtimestamp(row.record.expires_at, UTC)
    state = row.record.state
    if isinstance(state, Closed):
        return ClosedDownstreamSetup(setup_id, expires_at, state.reason)
    if isinstance(state, Registration):
        return RegisteredDownstreamSetup(setup_id, expires_at, state.connector_id, state.authorization_mode)
    if now >= row.record.expires_at:
        closed = Closed(kind="closed", reason="expired")
    elif operation is _Action.CANCEL:
        closed = Closed(kind="closed", reason="cancelled")
    else:
        result = await _pending(session, state, setup_id, expires_at, operation is _Action.REVIEW)
        if not isinstance(result, Closed):
            return result
        closed = result
    await _finish(session, row, closed, now)
    return ClosedDownstreamSetup(setup_id, expires_at, closed.reason)


class DownstreamSetupService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime]) -> None:
        self._database = database
        self._clock = clock

    async def prepare(self, command: PrepareDownstreamSetup) -> DownstreamSetupResult:
        try:
            proposal = Proposal(
                kind="pending", endpoint_url=_ENDPOINT.validate_python(command.endpoint_url) if command.endpoint_url else "",
                display_name=_NAME.validate_python(command.display_name) if command.display_name else "",
                capability_description=command.capability_description,
                tool_name_prefix=command.tool_name_prefix,
                public_path=command.public_path, authentication=command.authentication,
                credential_action=command.credential_action, connector_id=command.connector_id,
                expected_revision=command.expected_revision,
            )
        except ValidationError:
            return SetupFailure("ineligible")
        return await self._run(IDEMPOTENCY_KEY, command.idempotency_key, proposal)

    async def status_by_key(self, idempotency_key: UUID) -> DownstreamSetupResult:
        return await self._run(IDEMPOTENCY_KEY, idempotency_key, _Action.INSPECT)

    async def status_by_id(self, setup_id: UUID) -> DownstreamSetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.INSPECT)

    async def browser_review(self, setup_id: UUID) -> DownstreamSetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.REVIEW)

    async def cancel(self, setup_id: UUID) -> DownstreamSetupResult:
        return await self._run(SETUP_ID, setup_id, _Action.CANCEL)

    async def _run(
        self, field: Field[ReviewRow, str], key: UUID, operation: _Action | Proposal,
    ) -> DownstreamSetupResult:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                now = int(self._clock().timestamp())
                await session.delete(SETUPS, DeleteQuery(LessThan(PURGE_AT, now + 1)))
                row = await session.find_one(SETUPS, _query(field, key))
                if isinstance(operation, Proposal):
                    fingerprint = sha256(operation.model_dump_json(exclude_defaults=True).encode()).hexdigest()
                    if row and row.record.fingerprint != fingerprint:
                        return SetupFailure("idempotency_conflict")
                    if not row:
                        row = await _prepare(session, key, operation, fingerprint, now)
                        if isinstance(row, SetupFailure):
                            return row
                if not row:
                    return SetupFailure("not_found")
                return await _resolve(session, row, operation, now)
        except (PersistenceBusyError, PersistenceDecodingError):
            return SetupFailure("unavailable")
        except PersistenceOperationError:
            return SetupFailure("unavailable" if operation in (_Action.INSPECT, _Action.REVIEW) else "write_unconfirmed")
