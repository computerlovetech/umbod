from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from typing import Literal, cast
from uuid import UUID, uuid4

from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    Field,
    InsertCommand,
    LessThan,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

from .configuration import (
    ConfiguredSkillSource,
    SkillSourceConfigurationFailure,
    SkillSourceDefinition,
    SkillSourceVersionConflict,
)
from .management import validate_source
from .ports import SkillSourceAccessChecker
from .schema import SkillSourceRow
from .setup_schema import (
    IDEMPOTENCY_KEY,
    PURGE_AT,
    SETUP_ID,
    SKILL_SOURCE_SETUP_TABLE,
    Closed,
    CreateSource,
    Decision,
    Pending,
    Saved,
    SetupKey,
    SetupRecord,
    SetupRow,
    SetupStatus,
    SourceProposal,
    UpdateSource,
)
from .sources import SkillSourceReadFailure
from .store import (
    create_source_in_session,
    get_source_in_session,
    replace_source_in_session,
)

__all__ = [
    "Closed",
    "CreateSource",
    "Pending",
    "Saved",
    "SetupFailure",
    "SetupStatus",
    "SkillSourceSetup",
    "SourceProposal",
    "UpdateSource",
]


class SetupFailure(StrEnum):
    NOT_FOUND = "not_found"
    CONFLICT = "idempotency_conflict"
    CHANGED = "changed"
    ALREADY_SAVED = "already_saved"
    INVALID = "invalid"
    UNAVAILABLE = "unavailable"
    UNCONFIRMED = "unconfirmed"


type _Result = SetupStatus | SetupFailure
_STORAGE_ERRORS = (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)


_RETENTION = timedelta(hours=24)
_REVIEW = timedelta(minutes=15)


@dataclass(frozen=True, slots=True)
class _Prepare:
    owner: str
    proposal: SourceProposal

    def fingerprint(self) -> str:
        return sha256(self.proposal.model_dump_json().encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class _Cancel:
    owner: str


@dataclass(frozen=True, slots=True)
class _Approval:
    owner: str
    reviewed: Pending
    source: SkillSourceDefinition


type _Action = _Prepare | _Approval | _Cancel | Literal["inspect"]


async def _current(session: ReadSession, proposal: SourceProposal) -> bool:
    if isinstance(proposal, CreateSource):
        return True
    target = await get_source_in_session(session, proposal.source_id)
    return (
        isinstance(target, SkillSourceRow)
        and target.configuration_version == proposal.expected_configuration_version
        and target.definition.root.type == proposal.source.type
    )


async def _save(session: DatabaseSession, approval: _Approval, *, registry: GrantTargetRegistry) -> Saved | SetupFailure:
    proposal = approval.reviewed.proposal
    configured: ConfiguredSkillSource | SkillSourceConfigurationFailure | SkillSourceVersionConflict
    if isinstance(proposal, CreateSource):
        configured = await create_source_in_session(session, approval.source)
    else:
        configured = await replace_source_in_session(
            session,
            proposal.source_id,
            proposal.expected_configuration_version,
            approval.source,
            registry=registry,
        )
    if not isinstance(configured, ConfiguredSkillSource):
        return SetupFailure.UNAVAILABLE
    return Saved(
        setup_id=approval.reviewed.setup_id,
        status="saved",
        source_id=configured.id,
        configuration_version=configured.configuration_version,
    )


async def _current_status(
    session: ReadSession, state: SetupStatus, now: datetime
) -> SetupStatus:
    if isinstance(state, Closed):
        return state
    if isinstance(state, Saved):
        target = await get_source_in_session(session, state.source_id)
        if (
            isinstance(target, SkillSourceRow)
            and target.configuration_version == state.configuration_version
        ):
            return state
    elif now >= state.expires_at:
        return Closed(setup_id=state.setup_id, status="expired")
    elif await _current(session, state.proposal):
        return state
    return Closed(setup_id=state.setup_id, status="changed")


async def _lookup(
    session: DatabaseSession, field: Field[SetupRow, str], identifier: UUID, now: datetime
) -> SetupRow | None:
    await session.delete(
        SKILL_SOURCE_SETUP_TABLE,
        DeleteQuery(LessThan(cast(Field[SetupRow, object], PURGE_AT), int(now.timestamp()) + 1)),
    )
    return await session.find_one(
        SKILL_SOURCE_SETUP_TABLE,
        Query[SetupRow, SetupRow](Equals(cast(Field[SetupRow, object], field), str(identifier)), AllFields(), Unordered()),
    )


async def _prepare(
    session: DatabaseSession, key: UUID, request: _Prepare, now: datetime
) -> _Result:
    if not await _current(session, request.proposal):
        return SetupFailure.CHANGED
    pending = Pending(
        setup_id=uuid4(),
        status="waiting_for_user",
        expires_at=now + _REVIEW,
        proposal=request.proposal,
    )
    row = SetupRow(
        setup_id=str(pending.setup_id),
        idempotency_key=str(key),
        purge_at=int((pending.expires_at + _RETENTION).timestamp()),
        record=SetupRecord(
            initiator_digest=request.owner,
            decision="undecided",
            fingerprint=request.fingerprint(),
            state=pending,
        ),
    )
    if not await session.insert(SKILL_SOURCE_SETUP_TABLE, InsertCommand(row=row)):
        return SetupFailure.UNAVAILABLE
    return pending


async def _resolve(
    session: DatabaseSession, row: SetupRow, action: _Action, now: datetime, *, registry: GrantTargetRegistry
) -> _Result:
    record = row.record
    if isinstance(action, _Prepare) and record.fingerprint != action.fingerprint():
        return SetupFailure.CONFLICT
    state = await _current_status(session, record.state, now)
    if isinstance(state, Saved) and isinstance(action, _Approval):
        return SetupFailure.ALREADY_SAVED
    decision = record.decision
    if isinstance(state, Pending) and isinstance(action, (_Approval, _Cancel)):
        decision = Decision(actor_digest=action.owner)
        if isinstance(action, _Approval):
            if action.reviewed != state:
                return SetupFailure.CHANGED
            result = await _save(session, action, registry=registry)
            if isinstance(result, SetupFailure):
                return result
            state = result
        else:
            state = Closed(setup_id=state.setup_id, status="cancelled")
    if state != record.state:
        updated = record.model_copy(update={"state": state, "decision": decision})
        purge_at = min(row.purge_at, int((now + _RETENTION).timestamp()))
        await session.upsert(
            SKILL_SOURCE_SETUP_TABLE,
            UpsertCommand(
                key=SetupKey(setup_id=row.setup_id),
                row=row.model_copy(update={"record": updated, "purge_at": purge_at}),
            ),
        )
    return state


@dataclass(frozen=True, slots=True)
class SkillSourceSetup:
    database: Database
    clock: Callable[[], datetime]
    registry: GrantTargetRegistry = field(kw_only=True)

    async def prepare(
        self, owner: str, idempotency_key: UUID, proposal: SourceProposal
    ) -> _Result:
        return await self._run(
            IDEMPOTENCY_KEY, idempotency_key, _Prepare(owner, proposal)
        )

    async def recover(self, idempotency_key: UUID) -> _Result:
        return await self._run(IDEMPOTENCY_KEY, idempotency_key, "inspect")

    async def status(self, setup_id: UUID) -> _Result:
        return await self._run(SETUP_ID, setup_id, "inspect")

    async def cancel(self, owner: str, setup_id: UUID) -> _Result:
        return await self._run(SETUP_ID, setup_id, _Cancel(owner))

    async def approve(
        self,
        owner: str,
        setup_id: UUID,
        source: SkillSourceDefinition,
        checker: SkillSourceAccessChecker,
    ) -> _Result | SkillSourceReadFailure:
        pending = await self._reviewable(setup_id)
        if not isinstance(pending, Pending):
            return pending
        if source.type != pending.proposal.source.type:
            return SetupFailure.INVALID
        access = await validate_source(source, checker)
        if access is not True:
            latest = await self._reviewable(setup_id)
            return access if isinstance(latest, Pending) else latest
        return await self._run(SETUP_ID, setup_id, _Approval(owner, pending, source))

    async def _reviewable(self, setup_id: UUID) -> Pending | Closed | SetupFailure:
        state = await self.status(setup_id)
        return SetupFailure.ALREADY_SAVED if isinstance(state, Saved) else state

    async def _run(
        self, field: Field[SetupRow, str], identifier: UUID, action: _Action
    ) -> _Result:
        committing = False
        try:
            async with self.database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                row = await _lookup(session, field, identifier, self.clock())
                now = self.clock()
                if row is not None:
                    result = await _resolve(session, row, action, now, registry=self.registry)
                    committing = (
                        not isinstance(result, SetupFailure)
                        and result != row.record.state
                    )
                elif isinstance(action, _Prepare):
                    result = await _prepare(session, identifier, action, now)
                    committing = isinstance(result, Pending)
                else:
                    return SetupFailure.NOT_FOUND
        except _STORAGE_ERRORS:
            return SetupFailure.UNCONFIRMED if committing else SetupFailure.UNAVAILABLE
        return result
