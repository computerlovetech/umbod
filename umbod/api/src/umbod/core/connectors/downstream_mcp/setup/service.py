from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Literal, TypedDict, Unpack
from uuid import UUID, uuid4

from pydantic import MISSING, TypeAdapter, ValidationError

from umbod.core.configuration.persistence import TextCipher
from umbod.core.connectors.downstream_setup_schema import (
    IDEMPOTENCY_KEY, PURGE_AT, SETUP_ID, SETUPS, Closed, PersonalReview, Proposal, Registration,
    ReplacementIntent, ReplacementProposal, ReviewKey, ReviewRecord, ReviewRow,
)
from umbod.core.connectors import native_setup_schema as native
from umbod.core.connectors.setup import RETENTION_SECONDS, REVIEW_SECONDS, SetupFailure, utc_now
from umbod.core.connectors.portable.setup import schema as portable
from umbod.core.connectors.setup_queries import find_setup, key_in_use, purge_setups
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, Equals, Field, NoFilter, PersistenceBusyError,
    PersistenceDecodingError, PersistenceOperationError, Query, TransactionMode, Unordered, UpsertCommand,
)

from ..models import ConnectorDefinition
from ..personal.oauth.configuration import PersonalOAuthConfiguration
from ..personal.oauth.proposal import ManualHint, PersonalOAuthHint, PersonalOAuthPrefill, PersonalOAuthProposal
from ..setup_identity import ReviewedReplacement, ReviewMechanism, SetupActor, SetupOwner
from ..stores.schema import CONNECTOR_DEFINITION_PUBLIC_PATH, CONNECTOR_DEFINITION_TABLE
from .authentication import OAuthAuthentication, UnspecifiedAuthentication, allows_update, authentication_for
from .inspection import DownstreamSnapshot, snapshot_in_session
from .models import (
    ClosedDownstreamSetup, DownstreamSetupConflict, DownstreamSetupEndpoint, DownstreamSetupName,
    DownstreamSetupResult, PendingDownstreamSetup, PendingDownstreamUpdate, PendingPersonalCreation,
    PrepareDownstreamSetup, PreparePersonalReplacement, RegisteredDownstreamSetup, ReprepareDownstreamSetup,
)
from .replacement import active_replacement, replacement_review

if TYPE_CHECKING:
    from umbod.core.administrator.human_interaction import Fresh


_ENDPOINT = TypeAdapter(DownstreamSetupEndpoint)
_NAME = TypeAdapter(DownstreamSetupName)


class _ServiceOptions(TypedDict, total=False):
    cipher: TextCipher | None


class _ReadOptions(TypedDict, total=False):
    owner: SetupOwner | None


class _ReviewOptions(TypedDict, total=False):
    actor: SetupActor | None


class _RegistrationOptions(_ReviewOptions, total=False):
    installation_id: str
    saved_policy_revision: str


@dataclass(frozen=True, slots=True)
class _Inspect:
    owner: SetupOwner | MISSING
    hint: PersonalOAuthHint | MISSING = MISSING


@dataclass(frozen=True, slots=True)
class _HumanReview:
    action: Literal["review", "cancel"]
    actor: SetupActor | MISSING


@dataclass(frozen=True, slots=True)
class _Discovery:
    setup_id: UUID
    endpoint_url: str


type _Operation = _Inspect | _HumanReview | ReprepareDownstreamSetup


def _authorized(review: PersonalReview, operation: _Operation) -> bool:
    if isinstance(operation, _HumanReview):
        return review.accepts(operation.actor)
    return isinstance(operation, _Inspect) and review.owner == operation.owner


async def _save(session: DatabaseSession, row: ReviewRow) -> None:
    await session.upsert(SETUPS, UpsertCommand(key=ReviewKey(setup_id=row.setup_id), row=row))


async def _finish(
    session: DatabaseSession, row: ReviewRow, state: Registration | Closed, now: int, *, actor: SetupActor | MISSING,
) -> None:
    await _save(session, ReviewRow(
        setup_id=row.setup_id, idempotency_key=row.idempotency_key,
        purge_at=min(row.purge_at, now + RETENTION_SECONDS),
        record=ReviewRecord(
            fingerprint=row.record.fingerprint, expires_at=row.record.expires_at, state=state,
            personal_review=row.record.personal_review, decided_by=actor,
        ),
    ))


def _registration(
    connector_id: str, authorization_mode: Literal["personal", "shared"], installation_id: str, saved_policy_revision: str,
) -> Registration:
    if authorization_mode == "personal" and not installation_id:
        raise DownstreamSetupConflict
    try:
        return Registration(
            kind="registered", connector_id=connector_id, authorization_mode=authorization_mode,
            installation_id=installation_id, saved_policy_revision=saved_policy_revision,
        )
    except ValidationError as error:
        raise DownstreamSetupConflict from error


async def register_setup_in_session(
    session: DatabaseSession, setup_id: UUID, connector_id: str, authorization_mode: Literal["personal", "shared"],
    **options: Unpack[_RegistrationOptions],
) -> None:
    row = await find_setup(session, SETUPS, SETUP_ID, setup_id)
    now = int(utc_now().timestamp())
    if not row or not isinstance(row.record.state, Proposal) or now >= row.record.expires_at:
        raise DownstreamSetupConflict
    if row.record.state.connector_id:
        raise DownstreamSetupConflict
    actor = options.get("actor") or MISSING
    installation_id = options.get("installation_id", "")
    review = row.record.personal_review
    if review is MISSING:
        if actor is not MISSING:
            raise DownstreamSetupConflict
    elif authorization_mode != "personal" or not review.accepts(actor):
        raise DownstreamSetupConflict
    registration = _registration(connector_id, authorization_mode, installation_id, options.get("saved_policy_revision", ""))
    await _finish(session, row, registration, now, actor=actor)


async def replace_personal_in_session(
    session: DatabaseSession, review: ReviewedReplacement, current: PersonalOAuthConfiguration,
    save: Callable[[], Awaitable[PersonalOAuthConfiguration]],
) -> PersonalOAuthConfiguration:
    row = await active_replacement(session, review, current)
    saved = await save()
    now = int(utc_now().timestamp())
    if (
        now >= row.record.expires_at or saved.connector_id != current.connector_id
        or saved.installation_id != current.installation_id
    ):
        raise DownstreamSetupConflict
    registration = _registration(saved.connector_id, "personal", saved.installation_id, saved.policy.revision)
    await _finish(session, row, registration, now, actor=review.actor)
    return saved


async def require_update_in_session(
    session: DatabaseSession, setup_id: UUID, definition: ConnectorDefinition, credential_replaced: bool,
    review_version: int, clock: Callable[[], datetime],
) -> ReviewRow:
    row = await find_setup(session, SETUPS, SETUP_ID, setup_id)
    now = int(clock().timestamp())
    if not row or not isinstance(row.record.state, Proposal) or now >= row.record.expires_at:
        raise DownstreamSetupConflict
    proposal = row.record.state.effective()
    if row.record.personal_review is not MISSING or not proposal.connector_id or proposal.review_version != review_version:
        raise DownstreamSetupConflict
    snapshot = await snapshot_in_session(session, definition.connector_id)
    if isinstance(snapshot, SetupFailure) or snapshot.revision != proposal.expected_revision:
        raise DownstreamSetupConflict
    if not allows_update(proposal, snapshot.definition):
        raise DownstreamSetupConflict
    review = _update_review(proposal, setup_id, datetime.fromtimestamp(row.record.expires_at, UTC), snapshot)
    if definition.endpoint_url != review.endpoint_url or authentication_for(definition) != review.authentication:
        raise DownstreamSetupConflict
    if review.credential_action in ("replace", "remove") and not credential_replaced:
        raise DownstreamSetupConflict
    if review.credential_action == "preserve" and credential_replaced and definition.auth_type != "none":
        raise DownstreamSetupConflict
    owner = await session.find_one(CONNECTOR_DEFINITION_TABLE, Query(
        Equals(CONNECTOR_DEFINITION_PUBLIC_PATH, definition.public_path), AllFields(), Unordered(),
    ))
    if owner and owner.connector_id != definition.connector_id:
        raise DownstreamSetupConflict
    return row


async def register_update_in_session(
    session: DatabaseSession, setup_id: UUID, definition: ConnectorDefinition, credential_replaced: bool,
    review_version: int, clock: Callable[[], datetime],
) -> None:
    row = await require_update_in_session(session, setup_id, definition, credential_replaced, review_version, clock)
    now = int(clock().timestamp())
    if now >= row.record.expires_at:
        raise DownstreamSetupConflict
    await _finish(session, row, Registration(
        kind="registered", connector_id=definition.connector_id, authorization_mode="shared",
    ), now, actor=MISSING)


async def close_deleted_setups_in_session(session: DatabaseSession, connector_id: str) -> None:
    now = int(utc_now().timestamp())
    rows = await session.find_many(SETUPS, Query(NoFilter(), AllFields(), Unordered()))
    for row in rows:
        state = row.record.state
        if isinstance(state, Registration) and state.authorization_mode == "personal":
            continue
        if isinstance(state, (Registration, Proposal, ReplacementProposal)) and state.connector_id == connector_id:
            await _finish(session, row, Closed(kind="closed", reason="deleted"), now, actor=MISSING)


async def _validate_generic(session: DatabaseSession, proposal: Proposal) -> SetupFailure | None:
    if proposal.connector_id:
        snapshot = await snapshot_in_session(session, proposal.connector_id)
        if isinstance(snapshot, SetupFailure):
            return snapshot
        if snapshot.revision != proposal.expected_revision or not allows_update(proposal, snapshot.definition):
            return SetupFailure("ineligible")
    elif isinstance(proposal.authentication, OAuthAuthentication):
        return SetupFailure("ineligible")
    elif proposal.expected_revision or proposal.credential_action != "preserve":
        return SetupFailure("ineligible")
    return None


def _proposal(command: PrepareDownstreamSetup | PreparePersonalReplacement) -> Proposal | ReplacementIntent | SetupFailure:
    try:
        if isinstance(command, PreparePersonalReplacement):
            return ReplacementIntent(
                kind="personal_replacement", connector_id=command.connector_id, expected_revision=command.expected_revision,
                expected_policy_revision=command.expected_policy_revision, personal_oauth=command.personal_oauth,
            )
        return Proposal(
            kind="pending", endpoint_url=_ENDPOINT.validate_python(command.endpoint_url) if command.endpoint_url else "",
            display_name=_NAME.validate_python(command.display_name) if command.display_name else "",
            capability_description=command.capability_description, tool_name_prefix=command.tool_name_prefix,
            public_path=command.public_path, authentication=command.authentication,
            credential_action=command.credential_action, connector_id=command.connector_id,
            expected_revision=command.expected_revision,
            personal_oauth=command.personal_oauth if command.personal_oauth is not None else MISSING,
        )
    except ValidationError:
        return SetupFailure("ineligible")


async def _pending(
    session: DatabaseSession, proposal: Proposal, setup_id: UUID, expires_at: datetime, browser: bool,
    review: PersonalReview | MISSING,
) -> PendingDownstreamSetup | Closed | SetupFailure:
    fields = (
        setup_id, expires_at, proposal.endpoint_url, proposal.display_name, proposal.capability_description,
        proposal.tool_name_prefix, proposal.public_path, proposal.authentication, proposal.credential_action,
        proposal.connector_id, False,
    )
    if review is not MISSING and proposal.metadata is not MISSING:
        prefill = proposal.personal_oauth if proposal.personal_oauth is not MISSING else PersonalOAuthPrefill()
        return PendingPersonalCreation(
            *fields, review.mechanism, PersonalOAuthProposal(prefill=prefill, metadata=proposal.metadata),
        )
    pending = PendingDownstreamSetup(*fields)
    if not proposal.connector_id:
        return pending
    snapshot = await snapshot_in_session(session, proposal.connector_id)
    if isinstance(snapshot, SetupFailure):
        return Closed(kind="closed", reason="deleted") if snapshot.code == "not_found" else snapshot
    if snapshot.revision != proposal.expected_revision or not allows_update(proposal.effective(), snapshot.definition):
        return Closed(kind="closed", reason="configuration_changed")
    if not browser:
        return pending
    return _update_review(proposal.effective(), setup_id, expires_at, snapshot)


def _update_review(
    proposal: Proposal, setup_id: UUID, expires_at: datetime, snapshot: DownstreamSnapshot,
) -> PendingDownstreamUpdate:
    current = snapshot.definition
    authentication = proposal.authentication
    if isinstance(authentication, UnspecifiedAuthentication):
        authentication = authentication_for(current)
    return PendingDownstreamUpdate(
        setup_id, expires_at, proposal.endpoint_url or current.endpoint_url, proposal.display_name or current.display_name,
        proposal.capability_description or current.capability_description, proposal.tool_name_prefix or current.tool_name_prefix,
        proposal.public_path or current.public_path, authentication, proposal.credential_action,
        proposal.connector_id, snapshot.credential_configured,
        proposal.review_version, current.endpoint_url, authentication_for(current),
    )


async def _reprepare(
    session: DatabaseSession, row: ReviewRow, correction: ReprepareDownstreamSetup, now: int,
) -> PendingDownstreamUpdate | SetupFailure:
    original = row.record.state
    if not isinstance(original, Proposal) or not original.connector_id or now >= row.record.expires_at:
        return SetupFailure("ineligible")
    if original.review_version != correction.review_version:
        return SetupFailure("ineligible")
    snapshot = await snapshot_in_session(session, original.connector_id)
    if isinstance(snapshot, SetupFailure):
        return SetupFailure("ineligible") if snapshot.code == "not_found" else snapshot
    endpoint = correction.endpoint_url
    if endpoint != snapshot.definition.endpoint_url:
        try:
            endpoint = _ENDPOINT.validate_python(endpoint)
        except ValidationError:
            return SetupFailure("configuration_failed")
    revised = original.model_copy(update={
        "correction": correction.model_copy(update={"review_version": original.review_version + 1, "endpoint_url": endpoint}),
    })
    effective = revised.effective()
    if snapshot.revision != original.expected_revision or not allows_update(effective, snapshot.definition):
        return SetupFailure("ineligible")
    record = row.record.model_copy(update={"state": revised})
    await _save(session, row.model_copy(update={"record": record}))
    return _update_review(effective, UUID(row.setup_id), datetime.fromtimestamp(record.expires_at, UTC), snapshot)


async def _resolve(
    session: DatabaseSession, row: ReviewRow, operation: _Operation, now: int, cipher: TextCipher | MISSING,
) -> DownstreamSetupResult:
    review = row.record.personal_review
    mechanism = review.mechanism if review is not MISSING else None
    if isinstance(operation, ReprepareDownstreamSetup):
        return await _reprepare(session, row, operation, now)
    setup_id = UUID(row.setup_id)
    expires_at = datetime.fromtimestamp(row.record.expires_at, UTC)
    state = row.record.state
    if isinstance(state, Closed):
        return ClosedDownstreamSetup(setup_id, expires_at, state.reason, mechanism)
    if isinstance(state, Registration):
        return RegisteredDownstreamSetup(
            setup_id, expires_at, state.connector_id, state.authorization_mode,
            state.installation_id, state.saved_policy_revision, mechanism,
        )
    decided_by = MISSING
    if now >= row.record.expires_at:
        closed = Closed(kind="closed", reason="expired")
    elif isinstance(operation, _HumanReview) and operation.action == "cancel":
        closed = Closed(kind="closed", reason="cancelled")
        decided_by = operation.actor if review is not MISSING else MISSING
    elif isinstance(state, ReplacementProposal):
        replacement = await replacement_review(session, cipher, state)
        if not isinstance(replacement, SetupFailure):
            return replacement.pending(row, human=isinstance(operation, _HumanReview))
        if replacement.code not in ("not_found", "ineligible"):
            return replacement
        closed = Closed(kind="closed", reason="deleted" if replacement.code == "not_found" else "configuration_changed")
    else:
        result = await _pending(session, state, setup_id, expires_at, isinstance(operation, _HumanReview), review)
        if not isinstance(result, Closed):
            return result
        closed = result
    await _finish(session, row, closed, now, actor=decided_by)
    return ClosedDownstreamSetup(setup_id, expires_at, closed.reason, mechanism)


@dataclass(frozen=True, slots=True)
class _Reservation:
    session: DatabaseSession
    key: UUID
    proposal: Proposal | ReplacementIntent
    now: int
    cipher: TextCipher | MISSING

    @property
    def fingerprint(self) -> str:
        return sha256(self.proposal.model_dump_json(exclude_defaults=True).encode()).hexdigest()

    async def occupied(self) -> bool:
        return (
            await key_in_use(self.session, portable.SETUPS, portable.IDEMPOTENCY_KEY, self.key, self.now)
            or await key_in_use(self.session, native.SETUPS, native.IDEMPOTENCY_KEY, self.key, self.now)
        )

    async def insert(self, proposal: Proposal | ReplacementProposal, review: PersonalReview | MISSING) -> ReviewRow:
        record = ReviewRecord(
            fingerprint=self.fingerprint, expires_at=self.now + REVIEW_SECONDS, state=proposal, personal_review=review,
        )
        row = ReviewRow(
            setup_id=str(uuid4()), idempotency_key=str(self.key), purge_at=record.expires_at + RETENTION_SECONDS, record=record,
        )
        await _save(self.session, row)
        return row

    async def generic(self) -> DownstreamSetupResult:
        if not isinstance(self.proposal, Proposal):
            return SetupFailure("ineligible")
        failure = await _validate_generic(self.session, self.proposal)
        if failure:
            return failure
        return await _resolve(self.session, await self.insert(self.proposal, MISSING), _Inspect(MISSING), self.now, self.cipher)

    async def personal(self, review: PersonalReview) -> DownstreamSetupResult | _Discovery:
        if isinstance(self.proposal, ReplacementIntent):
            replacement = await replacement_review(self.session, self.cipher, self.proposal)
            if isinstance(replacement, SetupFailure):
                return replacement
            return replacement.pending(await self.insert(replacement.proposal, review), human=False)
        hint = ManualHint(reason="unavailable" if self.proposal.endpoint_url else "missing_endpoint")
        row = await self.insert(self.proposal.model_copy(update={"metadata": hint}), review)
        if self.proposal.endpoint_url:
            return _Discovery(UUID(row.setup_id), self.proposal.endpoint_url)
        return await _resolve(self.session, row, _Inspect(review.owner), self.now, self.cipher)


async def _fresh(_: _Reservation) -> Fresh:
    from umbod.core.administrator.human_interaction import Fresh

    return Fresh()


@dataclass(frozen=True, slots=True)
class _Preparation[T]:
    proposal: Proposal | ReplacementIntent
    owner: SetupOwner | MISSING
    reserve: Callable[[_Reservation], Awaitable[T]]

    async def apply(self, reservation: _Reservation, row: ReviewRow | MISSING) -> DownstreamSetupResult | T:
        if row is MISSING:
            if await reservation.occupied():
                return SetupFailure("idempotency_conflict")
            return await self.reserve(reservation)
        review = row.record.personal_review
        if review is not MISSING and review.owner != self.owner:
            return SetupFailure("not_found")
        if row.record.fingerprint != reservation.fingerprint:
            return SetupFailure("idempotency_conflict")
        return await _resolve(reservation.session, row, _Inspect(self.owner), reservation.now, reservation.cipher)


async def _attach_hint(session: DatabaseSession, row: ReviewRow, hint: PersonalOAuthHint, now: int) -> ReviewRow:
    proposal = row.record.state
    if row.record.personal_review is MISSING or not isinstance(proposal, Proposal) or now >= row.record.expires_at:
        return row
    if proposal.metadata != ManualHint(reason="unavailable"):
        return row
    if isinstance(hint, ManualHint):
        if hint.reason == "missing_endpoint":
            return row
    elif hint.endpoint_url != proposal.endpoint_url:
        return row
    enriched = proposal.model_copy(update={"metadata": hint})
    updated = row.model_copy(update={"record": row.record.model_copy(update={"state": enriched})})
    await _save(session, updated)
    return updated


class DownstreamSetupService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime], **options: Unpack[_ServiceOptions]) -> None:
        self._database = database
        self._clock = clock
        self._cipher = options.get("cipher") or MISSING

    async def prepare(self, command: PrepareDownstreamSetup) -> DownstreamSetupResult:
        return await self._propose(command, owner=MISSING, reserve=_Reservation.generic)

    async def recover_personal(
        self, command: PrepareDownstreamSetup | PreparePersonalReplacement, *, owner: SetupOwner,
    ) -> DownstreamSetupResult | Fresh:
        return await self._propose(command, owner=owner, reserve=_fresh)

    async def prepare_personal(
        self, command: PrepareDownstreamSetup | PreparePersonalReplacement, *, owner: SetupOwner, mechanism: ReviewMechanism,
        discover: Callable[[str], Awaitable[PersonalOAuthHint]],
    ) -> DownstreamSetupResult:
        review = PersonalReview(owner=owner, mechanism=mechanism)
        result = await self._propose(command, owner=owner, reserve=lambda reservation: reservation.personal(review))
        if not isinstance(result, _Discovery):
            return result
        hint = await discover(result.endpoint_url)
        return await self._run(SETUP_ID, result.setup_id, _Inspect(owner, hint))

    async def _propose[T](
        self, command: PrepareDownstreamSetup | PreparePersonalReplacement, *, owner: SetupOwner | MISSING,
        reserve: Callable[[_Reservation], Awaitable[T]],
    ) -> DownstreamSetupResult | T:
        proposal = _proposal(command)
        if isinstance(proposal, SetupFailure):
            return proposal
        if owner is not MISSING and isinstance(proposal, Proposal) and not proposal.personal_creation:
            return SetupFailure("ineligible")
        if owner is MISSING and proposal.personal_oauth is not MISSING:
            return SetupFailure("ineligible")
        return await self._run(IDEMPOTENCY_KEY, command.idempotency_key, _Preparation(proposal, owner, reserve))

    async def status_by_key(self, idempotency_key: UUID, **options: Unpack[_ReadOptions]) -> DownstreamSetupResult:
        return await self._run(IDEMPOTENCY_KEY, idempotency_key, _Inspect(options.get("owner") or MISSING))

    async def status_by_id(self, setup_id: UUID, **options: Unpack[_ReadOptions]) -> DownstreamSetupResult:
        return await self._run(SETUP_ID, setup_id, _Inspect(options.get("owner") or MISSING))

    async def browser_review(self, setup_id: UUID, **options: Unpack[_ReviewOptions]) -> DownstreamSetupResult:
        return await self._run(SETUP_ID, setup_id, _HumanReview("review", options.get("actor") or MISSING))

    async def reprepare(self, setup_id: UUID, correction: ReprepareDownstreamSetup) -> DownstreamSetupResult:
        return await self._run(SETUP_ID, setup_id, correction)

    async def cancel(self, setup_id: UUID, **options: Unpack[_ReviewOptions]) -> DownstreamSetupResult:
        return await self._run(SETUP_ID, setup_id, _HumanReview("cancel", options.get("actor") or MISSING))

    async def _run[T](
        self, field: Field[ReviewRow, str], key: UUID, operation: _Operation | _Preparation[T],
    ) -> DownstreamSetupResult | T:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                now = int(self._clock().timestamp())
                await purge_setups(session, SETUPS, PURGE_AT, now)
                row = await find_setup(session, SETUPS, field, key)
                if isinstance(operation, _Preparation):
                    return await operation.apply(_Reservation(session, key, operation.proposal, now, self._cipher), row or MISSING)
                if not row:
                    return SetupFailure("not_found")
                review = row.record.personal_review
                if review is not MISSING and not _authorized(review, operation):
                    return SetupFailure("not_found")
                if isinstance(operation, _Inspect) and operation.hint is not MISSING:
                    row = await _attach_hint(session, row, operation.hint, now)
                return await _resolve(session, row, operation, now, self._cipher)
        except (PersistenceBusyError, PersistenceDecodingError):
            return SetupFailure("unavailable")
        except PersistenceOperationError:
            if isinstance(operation, _Preparation) and operation.reserve is _fresh:
                return SetupFailure("unavailable")
            if isinstance(operation, _Inspect) or isinstance(operation, _HumanReview) and operation.action == "review":
                return SetupFailure("unavailable")
            return SetupFailure("write_unconfirmed")
