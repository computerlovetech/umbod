from hashlib import sha256
from uuid import UUID

from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.persistence import (
    AllFields, AllOf, DatabaseSession, Equals, GreaterThan, InsertCommand, PersistenceOperationError, Query, ReadSession,
    Unordered, UpsertCommand,
)

from .models import ActionReview, Attempt, PreparedDeletion
from .schema import (
    DELETION_REVIEWS, EXPIRES_AT, INTERACTION_ID, TARGET_KEY, ActionPayload, ProcessingClaim,
    RecordedDecision, ReviewKey, ReviewOwner, ReviewPayload, ReviewRow, target_key,
)


def challenge_digest(challenge: str) -> str:
    return sha256(challenge.encode()).hexdigest()


def challenge_id(digest: str) -> UUID:
    return UUID(hex=digest[:32], version=4)


def current_review(row: ReviewRow, now: int) -> ActionReview:
    review = row.action.review
    if isinstance(row.action.decision, ProcessingClaim):
        return review.model_copy(update={
            "status": "indeterminate", "mutation": "unknown", "next_action": "inspect_before_retry",
        })
    if review.status == "pending" and row.expires_at <= now:
        return review.model_copy(update={"status": "expired", "next_action": "new_request"})
    return review


def attempt_for(row: ReviewRow, now: int) -> Attempt:
    review = current_review(row, now)
    return Attempt(review.interaction_id, row.action.target, Mechanism(review.mechanism), review)


async def lookup(session: ReadSession, interaction_id: UUID) -> ReviewRow | None:
    return await session.find_one(
        DELETION_REVIEWS, Query(Equals(INTERACTION_ID, str(interaction_id)), AllFields(), Unordered()),
    )


async def pending_for(
    session: ReadSession, target: PreparedDeletion, owner: ReviewOwner, now: int,
) -> Attempt | None:
    query = Query(AllOf((
        Equals(TARGET_KEY, target_key(target)), GreaterThan(EXPIRES_AT, now),
    )), AllFields(), Unordered())
    for row in await session.find_many(DELETION_REVIEWS, query):
        payload = row.action
        if payload.review.status == "pending" and payload.target == target and payload.owner == owner:
            return attempt_for(row, now)
    return None


async def insert(session: DatabaseSession, payload: ActionPayload) -> None:
    row = ReviewRow(
        interaction_id=str(payload.review.interaction_id), payload=ReviewPayload(payload),
        expires_at=int(payload.review.expires_at.timestamp()), target_key=target_key(payload.target),
    )
    if not await session.insert(DELETION_REVIEWS, InsertCommand(row=row)):
        raise PersistenceOperationError("Deletion interaction ID already reserved")


async def record(
    session: DatabaseSession, row: ReviewRow, review: ActionReview, decision: ProcessingClaim | RecordedDecision,
) -> ActionPayload:
    action = row.action.model_copy(update={"review": review, "decision": decision})
    updated = ReviewRow(
        interaction_id=row.interaction_id, payload=ReviewPayload(action),
        expires_at=row.expires_at, target_key=row.target_key,
    )
    await session.upsert(DELETION_REVIEWS, UpsertCommand(
        key=ReviewKey(interaction_id=row.interaction_id), row=updated,
    ))
    return action
