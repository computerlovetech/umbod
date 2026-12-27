from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from umbod.core.connectors.configuration_submission import ConfigurationInvalid, ConfigurationUnavailable
from umbod.core.connectors.sdk.managed.administration import SdkRuntimeConflict, SdkRuntimeUnavailable
from umbod.core.connectors.sdk.managed.binding_batch import BindingBatch, BindingBatchService
from umbod.core.connectors.sdk.managed.binding_deletion import BindingFailure
from umbod.core.connectors.sdk.managed.catalog_models import StaleConfiguration
from umbod.core.connectors.sdk.managed.configuration import (
    CheckedCandidate, CommitGuard, ConfigurationAccessDenied, PreparedConfiguration, RejectedSettings, SettingsCheck,
)
from umbod.core.connectors.sdk.managed.http_authentication import SdkHttpAuthenticationError
from umbod.core.connectors.sdk.managed.pinned_source import PinnedSdkSourceUnavailable
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.persistence import Database, DatabaseSession, ReadSession, TransactionMode

from . import store
from .models import BindingBatchReview, BindingBatchTarget, ReviewActor, ReviewDecision, consequences
from .schema import BindingBatchPayload, ProcessingClaim, RecordedDecision, ReviewRow


@dataclass(frozen=True)
class _Claimed:
    action: BindingBatchPayload
    prepared: PreparedConfiguration = field(repr=False)


class _Expired(Exception):
    pass


def _current(row: ReviewRow, review: BindingBatchReview, now: int) -> BindingBatchReview:
    if review.status == "pending" and row.expires_at <= now:
        return review.model_copy(update={"status": "expired", "next_action": "new_request"})
    return store.current_review(row, review, now)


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
                operation="save_sdk_bindings", interaction_id=interaction_id, mechanism="browser_review",
                status="pending", expires_at=datetime.fromtimestamp(int(self.clock()) + 300, UTC),
                consequences=consequences(target), mutation="not_started", next_action="await_decision",
                target=BindingBatchTarget.from_prepared(target), receipt=None,
            )
            await store.insert(session, BindingBatchPayload(
                purpose="workspace_save_sdk_bindings:v1", source="workspace", initiator=actor,
                client_id="", challenge_digest="", target=target, review=review, decision="undecided",
            ))
            return review

    async def inspect_binding_batch(self, interaction_id: UUID, actor: ReviewActor) -> BindingBatchReview | None:
        async with self.database.read_session() as session:
            owned = await _owned(session, interaction_id, actor)
            if not owned:
                return None
            row, action = owned
            return _current(row, action.review, int(self.clock()))

    async def cancel_binding_batch(self, interaction_id: UUID, actor: ReviewActor) -> BindingBatchReview | None:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            owned = await _owned(session, interaction_id, actor)
            if not owned:
                return None
            row, action = owned
            now = int(self.clock())
            current = _current(row, action.review, now)
            if current.status not in ("pending", "indeterminate"):
                return current
            return await _finish(session, row, store.stopped(action.review, ReviewDecision.CANCEL), now)

    async def _reject_claim(
        self, claimed: BindingBatchPayload, outcome: BindingBatchReview,
    ) -> BindingBatchReview | None:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            owned = await _owned(session, claimed.review.interaction_id, claimed.initiator)
            if not owned:
                return None
            row, action = owned
            now = int(self.clock())
            current = _current(row, action.review, now)
            if action != claimed:
                return current
            return await _finish(session, row, current if current.status == "expired" else outcome, now)

    async def _claim(
        self, interaction_id: UUID, actor: ReviewActor, command: BindingBatch, service: BindingBatchService, guard: CommitGuard,
    ) -> _Claimed | BindingBatchReview | None:
        command = deepcopy(command)
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            owned = await _owned(session, interaction_id, actor)
            if not owned:
                return None
            row, action = owned
            if not await guard(session):
                raise ConfigurationAccessDenied()
            service.require_match(
                action.target, command, interaction_id=interaction_id, issuer=actor.issuer, subject=actor.subject,
            )
            now = int(self.clock())
            review = _current(row, action.review, now)
            if review.status != "pending":
                return review
            try:
                prepared = await service.stage_in_session(session, action.target, command)
            except (StaleConfiguration, ManagedConnectorNotFound) as error:
                return await _finish(session, row, _stale(review, error), now)
            claim = ProcessingClaim(owner=self.new_id())
            claimed = action.model_copy(update={"decision": claim})
            await store.record(session, row, review, claim)
            return _Claimed(claimed, prepared)

    async def _commit(
        self, claim: _Claimed, checked: CheckedCandidate, service: BindingBatchService, guard: CommitGuard,
    ) -> BindingBatchReview | None:
        claimed = claim.action
        review = claimed.review

        async def unexpired_guard(session: ReadSession) -> bool:
            allowed = await guard(session)
            if self.clock() >= review.expires_at.timestamp():
                raise _Expired()
            return allowed

        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            owned = await _owned(session, review.interaction_id, claimed.initiator)
            if not owned:
                return None
            row, action = owned
            now = int(self.clock())
            if action != claimed:
                return _current(row, action.review, now)
            if row.expires_at <= now:
                return await _finish(session, row, _current(row, review, now), now)
            await service.apply_in_session(session, claim.prepared, checked, guard=unexpired_guard)
            return await _finish(session, row, store.completed(review, action.receipt()), now)

    async def approve_binding_batch(
        self, interaction_id: UUID, actor: ReviewActor, command: BindingBatch, service: BindingBatchService,
        check: SettingsCheck, *, guard: CommitGuard,
    ) -> BindingBatchReview | None:
        claim = await self._claim(interaction_id, actor, command, service, guard)
        if not isinstance(claim, _Claimed):
            return claim
        claimed = claim.action
        review = claimed.review
        invalid = store.stopped(review, ReviewDecision.INVALID)
        try:
            checked = await service.validate(claim.prepared, check)
            return await self._commit(claim, checked, service, guard)
        except (StaleConfiguration, ManagedConnectorNotFound) as error:
            return await self._reject_claim(claimed, _stale(review, error))
        except _Expired:
            return await self._reject_claim(claimed, review.model_copy(update={"status": "expired", "next_action": "new_request"}))
        except (ConfigurationInvalid, RejectedSettings):
            return await self._reject_claim(claimed, invalid)
        except (
            ConfigurationAccessDenied, ConfigurationUnavailable, SdkRuntimeUnavailable, SdkRuntimeConflict,
            ManagedCatalogUnavailable, PinnedSdkSourceUnavailable, SdkHttpAuthenticationError,
        ):
            await self._reject_claim(claimed, invalid)
            raise
