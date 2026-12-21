from hashlib import sha256
from uuid import UUID

from umbod.core.administrator.connector_deletion import PreparedConnectorDeletion
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.persistence import (
    AllFields, AllOf, DatabaseSession, Equals, GreaterThan, InsertCommand, PersistenceOperationError, Query, ReadSession,
    Unordered, UpsertCommand,
)

from .models import Attempt, Review, ReviewActor
from .schema import (
    CONNECTOR_ID, DELETION_REVIEWS, EXPIRES_AT, INTERACTION_ID, ProcessingClaim, RecordedDecision, ReviewKey, ReviewPayload, ReviewRow, ReviewSource,
)


def challenge_digest(challenge: str) -> str:
    return sha256(challenge.encode()).hexdigest()


def challenge_id(digest: str) -> UUID:
    return UUID(hex=digest[:32], version=4)


def current_review(row: ReviewRow, now: int) -> Review:
    review = row.payload.review
    if isinstance(row.payload.decision, ProcessingClaim):
        return review.model_copy(update={
            "status": "indeterminate", "mutation": "unknown", "next_action": "inspect_before_retry",
        })
    if review.status == "pending" and row.expires_at <= now:
        return review.model_copy(update={"status": "expired", "next_action": "new_request"})
    return review


def attempt_for(row: ReviewRow, now: int) -> Attempt:
    review = current_review(row, now)
    return Attempt(review.interaction_id, row.payload.target, Mechanism(review.mechanism), review)


async def lookup(session: ReadSession, interaction_id: UUID) -> ReviewRow | None:
    return await session.find_one(
        DELETION_REVIEWS, Query(Equals(INTERACTION_ID, str(interaction_id)), AllFields(), Unordered()),
    )


async def pending_for(
    session: ReadSession, target: PreparedConnectorDeletion, initiator: ReviewActor, client_id: str, source: ReviewSource, now: int,
) -> Attempt | None:
    query = Query(AllOf((
        Equals(CONNECTOR_ID, target.connector_id), GreaterThan(EXPIRES_AT, now),
    )), AllFields(), Unordered())
    for row in await session.find_many(DELETION_REVIEWS, query):
        payload = row.payload
        if (
            payload.review.status == "pending" and payload.target == target
            and payload.source == source and payload.initiator == initiator and payload.client_id == client_id
        ):
            return attempt_for(row, now)
    return None


async def insert(session: DatabaseSession, payload: ReviewPayload) -> None:
    row = ReviewRow(
        interaction_id=str(payload.review.interaction_id), payload=payload,
        expires_at=int(payload.review.expires_at.timestamp()), connector_id=payload.target.connector_id,
    )
    if not await session.insert(DELETION_REVIEWS, InsertCommand(row=row)):
        raise PersistenceOperationError("Deletion interaction ID already reserved")


async def record(
    session: DatabaseSession, row: ReviewRow, review: Review, decision: ProcessingClaim | RecordedDecision,
) -> ReviewPayload:
    payload = row.payload.model_copy(update={"review": review, "decision": decision})
    await session.upsert(DELETION_REVIEWS, UpsertCommand(
        key=ReviewKey(interaction_id=row.interaction_id), row=row.model_copy(update={"payload": payload}),
    ))
    return payload
