from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from umbod.core.connectors.configuration_submission import ConfigurationInvalid
from umbod.core.connectors.portable.managed.binding_batch import BindingBatch, BindingBatchService
from umbod.core.connectors.portable.managed.binding_deletion import BindingFailure
from umbod.core.connectors.portable.managed.catalog_models import StaleConfiguration
from umbod.core.connectors.portable.managed.configuration import RejectedSettings, SettingsCheck
from umbod.core.connectors.portable.managed.ports import ManagedConnectorNotFound
from umbod.core.persistence import Database, DatabaseSession, ReadSession, TransactionMode

from . import store
from .models import BindingBatchReview, BindingBatchTarget, ReviewActor, ReviewDecision, consequences
from .schema import BindingBatchPayload, ProcessingClaim, RecordedDecision, ReviewRow


async def _owned(
    session: ReadSession, interaction_id: UUID, actor: ReviewActor,
) -> tuple[ReviewRow, BindingBatchPayload] | None:
    row = await store.lookup_stored(session, interaction_id)
    if row and isinstance(row.action, BindingBatchPayload) and row.action.initiator == actor:
        return row, row.action
    return None


async def _finish(
    session: DatabaseSession, row: ReviewRow, review: BindingBatchReview, now: int,
) -> BindingBatchReview:
    decision = ReviewDecision.CANCEL if review.status == "cancelled" else ReviewDecision.APPROVE
    await store.record(session, row, review, RecordedDecision(actor=row.action.initiator, decided_at=now, decision=decision))
    return review


def _stale(review: BindingBatchReview, error: StaleConfiguration | ManagedConnectorNotFound) -> BindingBatchReview:
    rejection = BindingFailure.MISSING if isinstance(error, ManagedConnectorNotFound) else BindingFailure.CHANGED
    return review.model_copy(update={"status": "stale", "next_action": "new_request", "rejection": rejection})


@dataclass(frozen=True)
class BindingBatchReviews:
    database: Database
    clock: Callable[[], float]
    new_id: Callable[[], UUID]

    async def prepare_binding_batch(
        self, command: BindingBatch, actor: ReviewActor, service: BindingBatchService,
    ) -> BindingBatchReview:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            interaction_id = self.new_id()
            target = await service.prepare_in_session(
                session, command, interaction_id=interaction_id, issuer=actor.issuer, subject=actor.subject,
            )
            review = BindingBatchReview(
                operation="save_portable_bindings", interaction_id=interaction_id, mechanism="browser_review",
                status="pending", expires_at=datetime.fromtimestamp(int(self.clock()) + 300, UTC),
                consequences=consequences(target), mutation="not_started", next_action="await_decision",
                target=BindingBatchTarget.from_prepared(target), receipt=None,
            )
            await store.insert(session, BindingBatchPayload(
                purpose="workspace_save_portable_bindings:v1", source="workspace", initiator=actor,
                client_id="", challenge_digest="", target=target, review=review, decision="undecided",
            ))
            return review

    async def inspect_binding_batch(self, interaction_id: UUID, actor: ReviewActor) -> BindingBatchReview | None:
        async with self.database.read_session() as session:
            owned = await _owned(session, interaction_id, actor)
            if not owned:
                return None
            row, action = owned
            return store.current_review(row, action.review, int(self.clock()))

    async def cancel_binding_batch(self, interaction_id: UUID, actor: ReviewActor) -> BindingBatchReview | None:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            owned = await _owned(session, interaction_id, actor)
            if not owned:
                return None
            row, action = owned
            now = int(self.clock())
            current = store.current_review(row, action.review, now)
            if current.status != "pending":
                return current
            return await _finish(session, row, store.stopped(current, ReviewDecision.CANCEL), now)

    async def approve_binding_batch(
        self, interaction_id: UUID, actor: ReviewActor, command: BindingBatch, service: BindingBatchService, check: SettingsCheck,
    ) -> BindingBatchReview | None:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            owned = await _owned(session, interaction_id, actor)
            if not owned:
                return None
            row, action = owned
            service.require_match(
                action.target, command, interaction_id=interaction_id, issuer=actor.issuer, subject=actor.subject,
            )
            now = int(self.clock())
            review = store.current_review(row, action.review, now)
            if review.status != "pending":
                return review
            try:
                prepared = await service.stage_in_session(session, action.target, command)
            except (StaleConfiguration, ManagedConnectorNotFound) as error:
                return await _finish(session, row, _stale(review, error), now)
            claimed = await store.record(session, row, review, ProcessingClaim(owner=self.new_id()))

        try:
            checked = await service.validate(prepared, check)
        except (ConfigurationInvalid, RejectedSettings):
            checked = ReviewDecision.INVALID

        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup_stored(session, interaction_id)
            if not row or row.action != claimed:
                return None
            now = int(self.clock())
            if row.expires_at <= now:
                outcome = review.model_copy(update={"status": "expired", "next_action": "new_request"})
            elif checked is ReviewDecision.INVALID:
                outcome = store.stopped(review, ReviewDecision.INVALID)
            else:
                try:
                    await service.apply_in_session(session, prepared, checked)
                except (StaleConfiguration, ManagedConnectorNotFound) as error:
                    outcome = _stale(review, error)
                else:
                    outcome = store.completed(review, action.receipt())
            return await _finish(session, row, outcome, now)
