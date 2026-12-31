from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import time
from typing import Literal, TypedDict, Unpack, cast, overload
from uuid import UUID, uuid4

from umbod.core.administrator.connectors.deletion import ConnectorDeletion, DeletableKind, DeletionRejected, PreparedConnectorDeletion
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.connectors.sdk.managed.binding_deletion import (
    BindingFailure, PreparedBindingDeletion, delete_binding_in_session, prepare_binding_in_session, recheck_binding_in_session,
)
from umbod.core.connectors.sdk.managed.binding_management import BindingSelection
from umbod.core.filesystem.namespaces import NamespaceDeletionRejection, PreparedNamespaceDeletion
from umbod.core.filesystem.stores.namespaces import (
    delete_prepared_namespace_in_session, prepare_delete_namespace_in_session, recheck_namespace_deletion_in_session,
)
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.groups import (
    GroupDeleted, GroupDeletionRejection, PreparedGroupDeletion,
    delete_prepared_group_in_session, prepare_delete_group_in_session, recheck_group_deletion_in_session,
)
from umbod.core.groups.stores.composition import group_catalogue_session
from umbod.core.invocation import ApprovalNonceConsumption, DatabaseApprovalNonceStore
from umbod.core.persistence import Database, DatabaseSession, TransactionMode
from umbod.core.skills.configuration import ConfigurationVersion
from umbod.core.skills.deletion import (
    SourceDeletionFailure, SourceDeletionTarget, delete_prepared_skill_source_in_session,
    prepare_delete_skill_source_in_session, recheck_skill_source_deletion_in_session,
)
from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings, PreparedMappingReset, ProviderGroupMappingsRevisionConflict,
    prepare_mapping_reset_in_session, reset_prepared_mappings_in_session,
)

from . import store
from .batch import BindingBatchReviews
from .models import (
    ActionReview, Attempt, BindingReview, BindingReviewTarget, GroupReview, GroupReviewTarget, MappingResetReview, NamespaceReview,
    NamespaceReviewTarget, PreparedAction, Reservation, Review, ReviewActor, ReviewDecision, ReviewState, ReviewTarget, SkillSourceReview, SkillSourceReviewTarget, consequences,
)
from .schema import (
    ActionPayload, BindingPayload, ConnectorPayload, GroupPayload, MappingResetPayload, NamespacePayload, ProcessingClaim,
    RecordedDecision, ReviewOwner, ReviewRow, SkillSourcePayload,
)


def _pending(target: PreparedAction, state: ReviewState, owner: ReviewOwner, digest: str) -> ActionPayload:
    if isinstance(target, PreparedMappingReset):
        return MappingResetPayload(
            purpose="admin_reset_provider_group_mappings:v1", source=owner.source, initiator=owner.initiator,
            client_id=owner.client_id, challenge_digest=digest, target=target, decision="undecided",
            review=MappingResetReview(
                **state.model_dump(), operation="reset_provider_group_mappings", target=target.override, receipt=None,
            ),
        )
    if isinstance(target, PreparedBindingDeletion):
        return BindingPayload(
            purpose="admin_delete_sdk_target_binding:v1", source=owner.source, initiator=owner.initiator,
            client_id=owner.client_id, challenge_digest=digest, target=target, decision="undecided",
            review=BindingReview(
                **state.model_dump(), operation="delete_sdk_target_binding",
                target=BindingReviewTarget.from_prepared(target), receipt=None,
            ),
        )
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
    if isinstance(target, SourceDeletionTarget):
        return SkillSourcePayload(
            purpose="admin_delete_skill_source:v1", source=owner.source, initiator=owner.initiator,
            client_id=owner.client_id, challenge_digest=digest, target=target, decision="undecided",
            review=SkillSourceReview(
                **state.model_dump(), operation="delete_skill_source", target=SkillSourceReviewTarget.from_prepared(target), receipt=None,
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
    *, registry: GrantTargetRegistry,
) -> ActionReview:
    review = payload.review
    if decision is not ReviewDecision.APPROVE:
        return store.stopped(review, decision)
    if isinstance(payload, MappingResetPayload):
        receipt = await reset_prepared_mappings_in_session(session, payload.target)
        if isinstance(receipt, ProviderGroupMappingsRevisionConflict):
            return review.model_copy(update={
                "status": "stale", "next_action": "new_request", "rejection": "provider_group_mappings_revision_conflict",
            })
        return store.completed(review, receipt)
    if isinstance(payload, ConnectorPayload):
        if isinstance(await ConnectorDeletion.delete_in_session(session, payload.target), DeletionRejected):
            return review.model_copy(update={"status": "stale", "next_action": "new_request"})
    elif isinstance(payload, (SkillSourcePayload, BindingPayload)):
        result = (
            await delete_binding_in_session(session, payload.target) if isinstance(payload, BindingPayload)
            else await delete_prepared_skill_source_in_session(session, payload.target, registry=registry)
        )
        if isinstance(result, (SourceDeletionFailure, BindingFailure)):
            return review.model_copy(update={
                "status": "stale", "next_action": "new_request", "rejection": result,
            })
    else:
        if isinstance(payload, NamespacePayload):
            result = await delete_prepared_namespace_in_session(session, payload.target, namespace_issuer, registry=registry)
        else:
            result = await delete_prepared_group_in_session(group_catalogue_session(session), payload.target)
        if result is not True and not isinstance(result, GroupDeleted):
            return review.model_copy(update={
                "status": "stale", "next_action": "new_request", "rejection": result.code,
            })
    return store.completed(review, payload.receipt())


def _bound(payload: ActionPayload, digest: str, initiator: ReviewActor, client_id: str) -> bool:
    return (
        payload.review.mechanism == "form_confirmation" and payload.challenge_digest == digest
        and payload.owner == ReviewOwner("mcp", initiator, client_id)
    )


async def _finish(
    session: DatabaseSession, row: ReviewRow, actor: ReviewActor, decision: ReviewDecision, now: int,
    namespace_issuer: str,
    *, registry: GrantTargetRegistry,
) -> ActionReview:
    if row.deletion.review.status != "pending" or row.expires_at <= now:
        return store.current_deletion(row, now)
    outcome = await _outcome(session, row.deletion, decision, namespace_issuer, registry=registry)
    await store.record(session, row, outcome, RecordedDecision(actor=actor, decided_at=now, decision=decision))
    return outcome


@dataclass(frozen=True)
class ActionReviews(BindingBatchReviews):
    registry: GrantTargetRegistry = field(kw_only=True)
    namespace_issuer: str = ""

    async def inspect(self, interaction_id: UUID) -> ActionReview | None:
        async with self.database.read_session() as session:
            row = await store.lookup(session, interaction_id)
            return store.current_deletion(row, int(self.clock())) if row else None

    async def inspect_mcp(self, interaction_id: UUID, initiator: ReviewActor, client_id: str) -> ActionReview | None:
        async with self.database.read_session() as session:
            row = await store.lookup(session, interaction_id)
            if not row:
                return None
            action = row.deletion
            if not isinstance(action, ConnectorPayload) and action.owner != ReviewOwner("mcp", initiator, client_id):
                return None
            return store.current_deletion(row, int(self.clock()))

    async def prepare_mapping_reset(
        self, expected_revision: str,
    ) -> PreparedMappingReset | EffectiveProviderGroupMappings | ProviderGroupMappingsRevisionConflict:
        async with self.database.read_session() as session:
            return await prepare_mapping_reset_in_session(session, expected_revision)

    async def prepare_workspace_mapping_reset(
        self, expected_revision: str, actor: ReviewActor,
    ) -> MappingResetReview | EffectiveProviderGroupMappings | ProviderGroupMappingsRevisionConflict:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            target = await prepare_mapping_reset_in_session(session, expected_revision)
            if not isinstance(target, PreparedMappingReset):
                return target
            owner = ReviewOwner("workspace", actor, "")
            reservation = await self._reserve(session, target, owner, Mechanism.BROWSER_REVIEW, "")
            return cast(MappingResetReview, reservation.attempt.review)

    async def prepare_binding(self, selection: BindingSelection) -> PreparedBindingDeletion | BindingFailure:
        async with self.database.read_session() as session:
            return await prepare_binding_in_session(session, selection)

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

    async def prepare_skill_source(
        self, source_id: UUID, expected_configuration_version: ConfigurationVersion,
    ) -> SourceDeletionTarget | SourceDeletionFailure:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await prepare_delete_skill_source_in_session(
                session, source_id, expected_configuration_version, registry=self.registry,
            )

    async def prepare_workspace_skill_source(
        self, source_id: UUID, expected_configuration_version: ConfigurationVersion, actor: ReviewActor,
    ) -> SkillSourceReview | SourceDeletionFailure:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            target = await prepare_delete_skill_source_in_session(
                session, source_id, expected_configuration_version, registry=self.registry,
            )
            if isinstance(target, SourceDeletionFailure):
                return target
            owner = ReviewOwner("workspace", actor, "")
            reservation = await self._reserve(session, target, owner, Mechanism.BROWSER_REVIEW, "")
            return cast(SkillSourceReview, reservation.attempt.review)

    async def pending(self, target: PreparedAction, initiator: ReviewActor, client_id: str) -> Attempt | None:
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

    @overload
    async def reserve(
        self, target: SourceDeletionTarget, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str,
    ) -> Reservation | SourceDeletionFailure: ...

    @overload
    async def reserve(
        self, target: PreparedBindingDeletion, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str,
    ) -> Reservation | BindingFailure: ...

    @overload
    async def reserve(
        self, target: PreparedMappingReset, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str,
    ) -> Reservation | ProviderGroupMappingsRevisionConflict: ...

    async def reserve(
        self, target: PreparedAction, initiator: ReviewActor, client_id: str,
        mechanism: Mechanism, challenge: str,
    ) -> (
        Reservation | GroupDeletionRejection | NamespaceDeletionRejection | SourceDeletionFailure | BindingFailure
        | ProviderGroupMappingsRevisionConflict
    ):
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            if isinstance(target, PreparedMappingReset):
                if await prepare_mapping_reset_in_session(session, target.override.revision) != target:
                    return ProviderGroupMappingsRevisionConflict()
            elif isinstance(target, PreparedGroupDeletion):
                current = await recheck_group_deletion_in_session(group_catalogue_session(session), target)
                if not isinstance(current, PreparedGroupDeletion):
                    return current
            elif isinstance(target, PreparedNamespaceDeletion):
                current = await recheck_namespace_deletion_in_session(session, target, self.namespace_issuer)
                if isinstance(current, NamespaceDeletionRejection):
                    return current
            elif isinstance(target, PreparedBindingDeletion):
                current = await recheck_binding_in_session(session, target)
                if isinstance(current, BindingFailure):
                    return current
            elif isinstance(target, SourceDeletionTarget):
                current = await recheck_skill_source_deletion_in_session(session, target, registry=self.registry)
                if isinstance(current, SourceDeletionFailure):
                    return current
            owner = ReviewOwner("mcp", initiator, client_id)
            return await self._reserve(session, target, owner, mechanism, challenge)

    async def _reserve(
        self, session: DatabaseSession, target: PreparedAction, owner: ReviewOwner,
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
            if not row or not _bound(row.deletion, digest, initiator, client_id):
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
            if not row or not _bound(row.deletion, digest, initiator, client_id):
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
            if not row or row.deletion != claimed:
                return None
            now = int(self.clock())
            if min(row.expires_at, consumption.expires_at) <= now:
                return store.current_deletion(row, now)
            if not await DatabaseApprovalNonceStore.consume_in_session(session, consumption):
                return store.current_deletion(row, now)
            return await _finish(session, row, initiator, decide(), now, self.namespace_issuer, registry=self.registry)

    async def decide_gui(
        self, interaction_id: UUID, actor: ReviewActor, decision: ReviewDecision, *,
        operation: Literal[
            "delete_connector", "delete_group", "delete_namespace", "delete_skill_source", "delete_sdk_target_binding",
            "reset_provider_group_mappings",
        ],
    ) -> ActionReview | None:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row = await store.lookup(session, interaction_id)
            if not row or row.action.review.operation != operation or row.action.review.mechanism == "form_confirmation":
                return None
            return await _finish(session, row, actor, decision, int(self.clock()), self.namespace_issuer, registry=self.registry)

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
            return await _finish(session, row, row.action.initiator, decision, now, self.namespace_issuer, registry=self.registry)


class _ReviewOptions(TypedDict, total=False):
    namespace_issuer: str


def create_action_reviews(
    database: Database, *, registry: GrantTargetRegistry, **options: Unpack[_ReviewOptions]
) -> ActionReviews:
    return ActionReviews(database, time, uuid4, registry=registry, **options)
