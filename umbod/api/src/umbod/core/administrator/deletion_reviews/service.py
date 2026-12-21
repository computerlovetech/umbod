from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import time
from typing import Literal, TypedDict, Unpack, cast, overload
from uuid import UUID, uuid4

from umbod.core.administrator.connector_deletion import ConnectorDeletion, DeletableKind, DeletionRejected, PreparedConnectorDeletion
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.filesystem.namespaces import NamespaceDeletionRejection, PreparedNamespaceDeletion
from umbod.core.filesystem.stores.namespaces import (
    delete_prepared_namespace_in_session, prepare_delete_namespace_in_session, recheck_namespace_deletion_in_session,
)
from umbod.core.groups import (
    GroupDeleted, GroupDeletionRejection, PreparedGroupDeletion,
    delete_prepared_group_in_session, prepare_delete_group_in_session, recheck_group_deletion_in_session,
)
from umbod.core.groups.stores.composition import group_catalogue_session
from umbod.core.invocation import ApprovalNonceConsumption, DatabaseApprovalNonceStore
from umbod.core.persistence import Database, DatabaseSession, TransactionMode

from . import store
from .models import (
    ActionReview, Attempt, GroupReview, GroupReviewTarget, NamespaceReview, NamespaceReviewTarget, PreparedDeletion,
    Reservation, Review, ReviewActor, ReviewDecision, ReviewState, ReviewTarget, consequences,
)
from .schema import (
    ActionPayload, ConnectorPayload, GroupPayload, NamespacePayload, ProcessingClaim, RecordedDecision, ReviewOwner, ReviewRow,
)


_STOPPED = {
    ReviewDecision.CANCEL: "cancelled",
    ReviewDecision.DECLINE: "declined",
    ReviewDecision.INVALID: "invalid",
    ReviewDecision.INDETERMINATE: "indeterminate",
}


def _pending(target: PreparedDeletion, state: ReviewState, owner: ReviewOwner, digest: str) -> ActionPayload:
    if isinstance(target, PreparedGroupDeletion):
        return GroupPayload(
            purpose="admin_delete_group:v1", source=owner.source, initiator=owner.initiator,
            client_id=owner.client_id, challenge_digest=digest, target=target, decision="undecided",
            review=GroupReview(
                **state.model_dump(), operation="delete_group", target=GroupReviewTarget.from_prepared(target), receipt=None,
            ),
        )
    if isinstance(target, PreparedNamespaceDeletion):
        return NamespacePayload(
            purpose="admin_delete_namespace:v1", source=owner.source, initiator=owner.initiator,
            client_id=owner.client_id, challenge_digest=digest, target=target, decision="undecided",
            review=NamespaceReview(
                **state.model_dump(), operation="delete_namespace", target=NamespaceReviewTarget.from_prepared(target), receipt=None,
            ),
        )
    return ConnectorPayload(
        purpose="admin_delete_connector:v1", source=owner.source, initiator=owner.initiator,
        client_id=owner.client_id, challenge_digest=digest, target=target, decision="undecided",
        review=Review(
            **state.model_dump(), operation="delete_connector", target=ReviewTarget.from_prepared(target), receipt=None,
        ),
    )


async def _outcome(
    session: DatabaseSession, payload: ActionPayload, decision: ReviewDecision, namespace_issuer: str,
) -> ActionReview:
    review = payload.review
    if decision is not ReviewDecision.APPROVE:
        uncertain = decision is ReviewDecision.INDETERMINATE
        return review.model_copy(update={
            "status": _STOPPED[decision], "mutation": "unknown" if uncertain else "not_started",
            "next_action": "inspect_before_retry" if uncertain else "new_request",
        })
    if isinstance(payload, ConnectorPayload):
        if isinstance(await ConnectorDeletion.delete_in_session(session, payload.target), DeletionRejected):
            return review.model_copy(update={"status": "stale", "next_action": "new_request"})
    else:
        if isinstance(payload, NamespacePayload):
            result = await delete_prepared_namespace_in_session(session, payload.target, namespace_issuer)
        else:
            result = await delete_prepared_group_in_session(group_catalogue_session(session), payload.target)
        if result is not True and not isinstance(result, GroupDeleted):
            return review.model_copy(update={
                "status": "stale", "next_action": "new_request", "rejection": result.code,
            })
    return review.model_copy(update={
        "status": "completed", "mutation": "completed", "next_action": "none",
        "receipt": payload.receipt(),
    })


def _bound(payload: ActionPayload, digest: str, initiator: ReviewActor, client_id: str) -> bool:
    return (
        payload.review.mechanism == "form_confirmation" and payload.challenge_digest == digest
        and payload.owner == ReviewOwner("mcp", initiator, client_id)
    )


async def _finish(
    session: DatabaseSession, row: ReviewRow, actor: ReviewActor, decision: ReviewDecision, now: int,
    namespace_issuer: str,
) -> ActionReview:
    if row.action.review.status != "pending" or row.expires_at <= now:
        return store.current_review(row, now)
    outcome = await _outcome(session, row.action, decision, namespace_issuer)
    await store.record(session, row, outcome, RecordedDecision(actor=actor, decided_at=now, decision=decision))
    return outcome


@dataclass(frozen=True)
class DeletionReviews:
    database: Database
    clock: Callable[[], float]
    new_id: Callable[[], UUID]
    namespace_issuer: str = ""

    async def inspect(self, interaction_id: UUID) -> ActionReview | None:
        async with self.database.read_session() as session:
            row = await store.lookup(session, interaction_id)
            return store.current_review(row, int(self.clock())) if row else None

    async def inspect_mcp(self, interaction_id: UUID, initiator: ReviewActor, client_id: str) -> ActionReview | None:
        async with self.database.read_session() as session:
            row = await store.lookup(session, interaction_id)
            if not row:
                return None
            action = row.action
            if not isinstance(action, ConnectorPayload) and action.owner != ReviewOwner("mcp", initiator, client_id):
                return None
            return store.current_review(row, int(self.clock()))

    async def prepare_group(self, group_id: str, expected_revision: int) -> PreparedGroupDeletion | GroupDeletionRejection:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await prepare_delete_group_in_session(group_catalogue_session(session), group_id, expected_revision)

    async def prepare_workspace_group(
        self, group_id: str, expected_revision: int, actor: ReviewActor,
    ) -> GroupReview | GroupDeletionRejection:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            target = await prepare_delete_group_in_session(group_catalogue_session(session), group_id, expected_revision)
            if not isinstance(target, PreparedGroupDeletion):
                return target
            owner = ReviewOwner("workspace", actor, "")
            reservation = await self._reserve(session, target, owner, Mechanism.BROWSER_REVIEW, "")
            return cast(GroupReview, reservation.attempt.review)

    async def prepare_namespace(
        self, namespace_id: UUID, expected_revision: int, expected_root_revision: int,
    ) -> PreparedNamespaceDeletion | NamespaceDeletionRejection:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await prepare_delete_namespace_in_session(
                session, namespace_id, expected_revision, expected_root_revision, self.namespace_issuer,
            )

    async def prepare_workspace_namespace(
        self, namespace_id: UUID, expected_revision: int, expected_root_revision: int, actor: ReviewActor,
    ) -> NamespaceReview | NamespaceDeletionRejection:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            target = await prepare_delete_namespace_in_session(
                session, namespace_id, expected_revision, expected_root_revision, self.namespace_issuer,
            )
            if isinstance(target, NamespaceDeletionRejection):
                return target
            owner = ReviewOwner("workspace", actor, "")
            reservation = await self._reserve(session, target, owner, Mechanism.BROWSER_REVIEW, "")
            return cast(NamespaceReview, reservation.attempt.review)

    async def pending(self, target: PreparedDeletion, initiator: ReviewActor, client_id: str) -> Attempt | None:
        async with self.database.read_session() as session:
            return await store.pending_for(session, target, ReviewOwner("mcp", initiator, client_id), int(self.clock()))

    async def prepare_workspace(self, kind: DeletableKind, connector_id: str, actor: ReviewActor) -> Review | DeletionRejected:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            target = await ConnectorDeletion.prepare_in_session(session, kind, connector_id)
            if isinstance(target, DeletionRejected):
                return target
            owner = ReviewOwner("workspace", actor, "")
            reservation = await self._reserve(session, target, owner, Mechanism.BROWSER_REVIEW, "")
            return cast(Review, reservation.attempt.review)

    @overload
    async def reserve(
        self, target: PreparedConnectorDeletion, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str,
    ) -> Reservation: ...

    @overload
    async def reserve(
        self, target: PreparedGroupDeletion, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str,
    ) -> Reservation | GroupDeletionRejection: ...

    @overload
    async def reserve(
        self, target: PreparedNamespaceDeletion, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str,
    ) -> Reservation | NamespaceDeletionRejection: ...

    async def reserve(
        self, target: PreparedDeletion, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str,
    ) -> Reservation | GroupDeletionRejection | NamespaceDeletionRejection:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            if isinstance(target, PreparedGroupDeletion):
                current = await recheck_group_deletion_in_session(group_catalogue_session(session), target)
                if not isinstance(current, PreparedGroupDeletion):
                    return current
            elif isinstance(target, PreparedNamespaceDeletion):
                current = await recheck_namespace_deletion_in_session(session, target, self.namespace_issuer)
                if isinstance(current, NamespaceDeletionRejection):
                    return current
            owner = ReviewOwner("mcp", initiator, client_id)
            return await self._reserve(session, target, owner, mechanism, challenge)

    async def _reserve(
        self, session: DatabaseSession, target: PreparedDeletion, owner: ReviewOwner,
        mechanism: Mechanism, challenge: str,
    ) -> Reservation:
        now = int(self.clock())
        pending = await store.pending_for(session, target, owner, now)
        if pending:
            return Reservation(pending, False)
        digest = store.challenge_digest(challenge) if challenge else ""
        interaction_id = store.challenge_id(digest) if digest else self.new_id()
        state = ReviewState(
            interaction_id=interaction_id, mechanism=mechanism.value, status="pending",
            expires_at=datetime.fromtimestamp(now + 300, UTC), consequences=consequences(target),
            mutation="not_started", next_action="await_decision",
        )
        action = _pending(target, state, owner, digest)
        await store.insert(session, action)
        return Reservation(Attempt(interaction_id, target, mechanism, action.review), True)

    async def native(self, challenge: str, initiator: ReviewActor, client_id: str) -> Attempt | None:
        if not challenge:
            return None
        digest = store.challenge_digest(challenge)
        async with self.database.read_session() as session:
            row = await store.lookup(session, store.challenge_id(digest))
            if not row or not _bound(row.action, digest, initiator, client_id):
                return None
            return store.attempt_for(row, int(self.clock()))

    async def decide_modern(
        self, attempt: Attempt, challenge: str, initiator: ReviewActor, client_id: str,
        consumption: ApprovalNonceConsumption, decide: Callable[[], ReviewDecision],
    ) -> ActionReview | None:
        digest = store.challenge_digest(challenge)
        if not challenge or attempt.interaction_id != store.challenge_id(digest):
            return None
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup(session, attempt.interaction_id)
            if not row or not _bound(row.action, digest, initiator, client_id):
                return None
            now = int(self.clock())
            current = store.attempt_for(row, now)
            if current.target != attempt.target or current.review.operation != attempt.review.operation:
                return None
            if current.review.status != "pending":
                return current.review
            if current != attempt or consumption.expires_at <= now:
                return None
            claim = ProcessingClaim(owner=self.new_id())
            claimed = await store.record(session, row, current.review, claim)

        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup(session, attempt.interaction_id)
            if not row or row.action != claimed:
                return None
            now = int(self.clock())
            if min(row.expires_at, consumption.expires_at) <= now:
                return store.current_review(row, now)
            if not await DatabaseApprovalNonceStore.consume_in_session(session, consumption):
                return store.current_review(row, now)
            return await _finish(session, row, initiator, decide(), now, self.namespace_issuer)

    async def decide_gui(
        self, interaction_id: UUID, actor: ReviewActor, decision: ReviewDecision, *,
        operation: Literal["delete_connector", "delete_group", "delete_namespace"],
    ) -> ActionReview | None:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup(session, interaction_id)
            if not row or row.action.review.operation != operation or row.action.review.mechanism == "form_confirmation":
                return None
            return await _finish(session, row, actor, decision, int(self.clock()), self.namespace_issuer)

    async def decide_native(self, attempt: Attempt, decision: ReviewDecision) -> ActionReview | None:
        if attempt.mechanism is not Mechanism.FORM_CONFIRMATION or attempt.review.mechanism != "form_confirmation":
            return None
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup(session, attempt.interaction_id)
            now = int(self.clock())
            if not row or row.action.source != "mcp" or row.action.challenge_digest or row.action.review.status != "pending":
                return None
            if row.action.target != attempt.target or row.action.review != attempt.review:
                return None
            return await _finish(session, row, row.action.initiator, decision, now, self.namespace_issuer)


class _ReviewOptions(TypedDict, total=False):
    namespace_issuer: str


def create_deletion_reviews(database: Database, **options: Unpack[_ReviewOptions]) -> DeletionReviews:
    return DeletionReviews(database, time, uuid4, **options)
