from hashlib import sha256
from uuid import UUID

from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.administrator.models import AdministratorModel
from umbod.core.persistence import (
    AllFields, AllOf, DatabaseSession, Equals, GreaterThan, InsertCommand, PersistenceOperationError, Query, ReadSession,
    Unordered, UpsertCommand,
)
from umbod.core.system_settings.provider_group_mappings import EffectiveProviderGroupMappings

from .models import ActionReview, Attempt, PreparedAction, ReviewDecision, StoredReview
from .schema import (
    ACTION_REVIEWS, EXPIRES_AT, INTERACTION_ID, TARGET_KEY, BindingBatchPayload, ProcessingClaim,
    RecordedDecision, ReviewKey, ReviewOwner, ReviewPayload, ReviewRow, StoredPayload, target_key,
)


_STOPPED = {
    ReviewDecision.CANCEL: "cancelled",
    ReviewDecision.DECLINE: "declined",
    ReviewDecision.INVALID: "invalid",
    ReviewDecision.INDETERMINATE: "indeterminate",
}


def stopped[R: StoredReview](review: R, decision: ReviewDecision) -> R:
    uncertain = decision is ReviewDecision.INDETERMINATE
    return review.model_copy(update={
        "status": _STOPPED[decision], "mutation": "unknown" if uncertain else "not_started",
        "next_action": "inspect_before_retry" if uncertain else "new_request",
    })


def completed[R: StoredReview](review: R, receipt: AdministratorModel | EffectiveProviderGroupMappings) -> R:
    return review.model_copy(update={
        "status": "completed", "mutation": "completed", "next_action": "none",
        "receipt": receipt,
    })


def challenge_digest(challenge: str) -> str:
    return sha256(challenge.encode()).hexdigest()


def challenge_id(digest: str) -> UUID:
    return UUID(hex=digest[:32], version=4)


def current_review[R: StoredReview](row: ReviewRow, review: R, now: int) -> R:
    if isinstance(row.action.decision, ProcessingClaim):
        return review.model_copy(update={
            "status": "indeterminate", "mutation": "unknown", "next_action": "inspect_before_retry",
        })
    if review.status == "pending" and row.expires_at <= now:
        return review.model_copy(update={"status": "expired", "next_action": "new_request"})
    return review


def current_deletion(row: ReviewRow, now: int) -> ActionReview:
    return current_review(row, row.deletion.review, now)


def attempt_for(row: ReviewRow, now: int) -> Attempt:
    review = current_deletion(row, now)
    return Attempt(review.interaction_id, row.deletion.target, Mechanism(review.mechanism), review)


async def lookup(session: ReadSession, interaction_id: UUID) -> ReviewRow | None:
    row = await lookup_stored(session, interaction_id)
    return None if row and isinstance(row.action, BindingBatchPayload) else row


async def lookup_stored(session: ReadSession, interaction_id: UUID) -> ReviewRow | None:
    return await session.find_one(
        ACTION_REVIEWS, Query(Equals(INTERACTION_ID, str(interaction_id)), AllFields(), Unordered()),
    )


async def pending_for(
    session: ReadSession, target: PreparedAction, owner: ReviewOwner, now: int,
) -> Attempt | None:
    query = Query(AllOf((
        Equals(TARGET_KEY, target_key(target)), GreaterThan(EXPIRES_AT, now),
    )), AllFields(), Unordered())
    for row in await session.find_many(ACTION_REVIEWS, query):
        payload = row.deletion
        if payload.review.status == "pending" and payload.target == target and payload.owner == owner:
            return attempt_for(row, now)
    return None


async def insert(session: DatabaseSession, payload: StoredPayload) -> None:
    row = ReviewRow(
        interaction_id=str(payload.review.interaction_id), payload=ReviewPayload(payload),
        expires_at=int(payload.review.expires_at.timestamp()), target_key=target_key(payload.target),
    )
    if not await session.insert(ACTION_REVIEWS, InsertCommand(row=row)):
        raise PersistenceOperationError("Deletion interaction ID already reserved")


async def record(
    session: DatabaseSession, row: ReviewRow, review: StoredReview, decision: ProcessingClaim | RecordedDecision,
) -> StoredPayload:
    action = row.action.model_copy(update={"review": review, "decision": decision})
    updated = ReviewRow(
        interaction_id=row.interaction_id, payload=ReviewPayload(action),
        expires_at=row.expires_at, target_key=row.target_key,
    )
    await session.upsert(ACTION_REVIEWS, UpsertCommand(
        key=ReviewKey(interaction_id=row.interaction_id), row=updated,
    ))
    return action
