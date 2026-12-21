from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import time
from uuid import UUID, uuid4

from umbod.core.administrator.connector_deletion import ConnectorDeletion, DeletableKind, DeletionRejected, PreparedConnectorDeletion
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.invocation import ApprovalNonceConsumption, DatabaseApprovalNonceStore
from umbod.core.persistence import Database, DatabaseSession, TransactionMode

from . import store
from .models import (
    Attempt, Connector, Receipt, Reservation, Review, ReviewActor, ReviewDecision, ReviewTarget, consequences,
)
from .schema import ProcessingClaim, RecordedDecision, ReviewPayload, ReviewRow, ReviewSource


_STOPPED = {
    ReviewDecision.CANCEL: "cancelled",
    ReviewDecision.DECLINE: "declined",
    ReviewDecision.INVALID: "invalid",
    ReviewDecision.INDETERMINATE: "indeterminate",
}


def _pending(target: PreparedConnectorDeletion, mechanism: Mechanism, interaction_id: UUID, now: int) -> Review:
    return Review(
        interaction_id=interaction_id, operation="delete_connector", mechanism=mechanism.value, status="pending",
        expires_at=datetime.fromtimestamp(now + 300, UTC),
        target=ReviewTarget.from_prepared(target),
        consequences=consequences(target), mutation="not_started", next_action="await_decision", receipt=None,
    )


async def _outcome(session: DatabaseSession, payload: ReviewPayload, decision: ReviewDecision) -> Review:
    review = payload.review
    target = payload.target
    if decision is not ReviewDecision.APPROVE:
        uncertain = decision is ReviewDecision.INDETERMINATE
        return review.model_copy(update={
            "status": _STOPPED[decision], "mutation": "unknown" if uncertain else "not_started",
            "next_action": "inspect_before_retry" if uncertain else "new_request",
        })
    result = await ConnectorDeletion.delete_in_session(session, target)
    if isinstance(result, DeletionRejected):
        return review.model_copy(update={"status": "stale", "next_action": "new_request"})
    connector = Connector(connector_kind=target.connector_kind, connector_id=target.connector_id)
    return review.model_copy(update={
        "status": "completed", "mutation": "completed", "next_action": "none",
        "receipt": Receipt(connector=connector, deleted=True),
    })


def _bound(payload: ReviewPayload, digest: str, initiator: ReviewActor, client_id: str) -> bool:
    return (
        payload.source == "mcp" and payload.review.mechanism == "form_confirmation" and payload.challenge_digest == digest
        and payload.initiator == initiator and payload.client_id == client_id
    )


async def _finish(
    session: DatabaseSession, row: ReviewRow, actor: ReviewActor, decision: ReviewDecision, now: int,
) -> Review:
    if row.payload.review.status != "pending" or row.expires_at <= now:
        return store.current_review(row, now)
    outcome = await _outcome(session, row.payload, decision)
    await store.record(session, row, outcome, RecordedDecision(actor=actor, decided_at=now, decision=decision))
    return outcome


@dataclass(frozen=True)
class DeletionReviews:
    database: Database
    clock: Callable[[], float]
    new_id: Callable[[], UUID]

    async def inspect(self, interaction_id: UUID) -> Review | None:
        async with self.database.read_session() as session:
            row = await store.lookup(session, interaction_id)
            return store.current_review(row, int(self.clock())) if row else None

    async def pending(self, target: PreparedConnectorDeletion, initiator: ReviewActor, client_id: str) -> Attempt | None:
        async with self.database.read_session() as session:
            return await store.pending_for(session, target, initiator, client_id, "mcp", int(self.clock()))

    async def prepare_workspace(self, kind: DeletableKind, connector_id: str, actor: ReviewActor) -> Review | DeletionRejected:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            target = await ConnectorDeletion.prepare_in_session(session, kind, connector_id)
            if isinstance(target, DeletionRejected):
                return target
            reservation = await self._reserve(session, target, actor, "", Mechanism.BROWSER_REVIEW, "", source="workspace")
            return reservation.attempt.review

    async def reserve(
        self, target: PreparedConnectorDeletion, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str,
    ) -> Reservation:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await self._reserve(session, target, initiator, client_id, mechanism, challenge, source="mcp")

    async def _reserve(
        self, session: DatabaseSession, target: PreparedConnectorDeletion, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str, *, source: ReviewSource,
    ) -> Reservation:
        now = int(self.clock())
        pending = await store.pending_for(session, target, initiator, client_id, source, now)
        if pending:
            return Reservation(pending, False)
        digest = store.challenge_digest(challenge) if challenge else ""
        interaction_id = store.challenge_id(digest) if digest else self.new_id()
        review = _pending(target, mechanism, interaction_id, now)
        await store.insert(session, ReviewPayload(
            purpose="admin_delete_connector:v1", source=source,
            initiator=initiator, client_id=client_id, challenge_digest=digest,
            target=target, review=review, decision="undecided",
        ))
        return Reservation(Attempt(interaction_id, target, mechanism, review), True)

    async def native(self, challenge: str, initiator: ReviewActor, client_id: str) -> Attempt | None:
        if not challenge:
            return None
        digest = store.challenge_digest(challenge)
        async with self.database.read_session() as session:
            row = await store.lookup(session, store.challenge_id(digest))
            if not row or not _bound(row.payload, digest, initiator, client_id):
                return None
            return store.attempt_for(row, int(self.clock()))

    async def decide_modern(
        self, attempt: Attempt, challenge: str, initiator: ReviewActor, client_id: str,
        consumption: ApprovalNonceConsumption, decide: Callable[[], ReviewDecision],
    ) -> Review | None:
        digest = store.challenge_digest(challenge)
        if not challenge or attempt.interaction_id != store.challenge_id(digest):
            return None
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup(session, attempt.interaction_id)
            if not row or not _bound(row.payload, digest, initiator, client_id):
                return None
            now = int(self.clock())
            current = store.attempt_for(row, now)
            if current.review.status != "pending":
                return current.review
            if current != attempt or consumption.expires_at <= now:
                return None
            claim = ProcessingClaim(owner=self.new_id())
            claimed = await store.record(session, row, current.review, claim)

        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup(session, attempt.interaction_id)
            if not row or row.payload != claimed:
                return None
            now = int(self.clock())
            if min(row.expires_at, consumption.expires_at) <= now:
                return store.current_review(row, now)
            if not await DatabaseApprovalNonceStore.consume_in_session(session, consumption):
                return store.current_review(row, now)
            return await _finish(session, row, initiator, decide(), now)

    async def decide_gui(self, interaction_id: UUID, actor: ReviewActor, decision: ReviewDecision) -> Review | None:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup(session, interaction_id)
            if not row or row.payload.review.mechanism == "form_confirmation":
                return None
            return await _finish(session, row, actor, decision, int(self.clock()))

    async def decide_native(self, attempt: Attempt, decision: ReviewDecision) -> Review | None:
        if attempt.mechanism is not Mechanism.FORM_CONFIRMATION or attempt.review.mechanism != "form_confirmation":
            return None
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup(session, attempt.interaction_id)
            now = int(self.clock())
            if not row or row.payload.source != "mcp" or row.payload.challenge_digest or row.payload.review.status != "pending":
                return None
            if row.payload.target != attempt.target or row.payload.review != attempt.review:
                return None
            return await _finish(session, row, row.payload.initiator, decision, now)


def create_deletion_reviews(database: Database) -> DeletionReviews:
    return DeletionReviews(database, time, uuid4)
