from dataclasses import dataclass
from typing import Annotated, Literal, Self, cast

from pydantic import ConfigDict, Field as DiscriminatorField, RootModel, UUID4, model_validator

from umbod.core.administrator.connectors.deletion import PreparedConnectorDeletion
from umbod.core.administrator.models import AdministratorModel
from umbod.core.connectors.portable.managed.binding_batch import PreparedBindingBatch
from umbod.core.connectors.portable.managed.binding_deletion import PreparedBindingDeletion
from umbod.core.filesystem.namespaces import PreparedNamespaceDeletion
from umbod.core.groups import PreparedGroupDeletion
from umbod.core.persistence import (
    Field, IntegerCodec, KeyCodec, PydanticJsonCodec, RowCodec, Table, TableIdentity, TextCodec,
)
from umbod.core.skills.deletion import SourceDeletionTarget
from umbod.core.system_settings.ports import SettingsNotConfigured
from umbod.core.system_settings.provider_group_mappings import EffectiveProviderGroupMappings, PreparedMappingReset
from umbod.core.system_settings.provider_group_mappings.changes import snapshot

from .models import (
    BindingBatchReceipt, BindingBatchReview, BindingBatchTarget, BindingReceipt, BindingReview, BindingReviewTarget,
    Connector, GroupReceipt, GroupReview, GroupReviewTarget, MappingResetReview, NamespaceReceipt, NamespaceReview, NamespaceReviewTarget,
    PreparedAction, Receipt, Review, ReviewActor, ReviewDecision, ReviewTarget, SkillSourceReceipt, SkillSourceReview, SkillSourceReviewTarget,
    consequences,
)


class ProcessingClaim(AdministratorModel):
    owner: UUID4


class RecordedDecision(AdministratorModel):
    actor: ReviewActor
    decided_at: int
    decision: ReviewDecision


type ReviewSource = Literal["mcp", "workspace"]


@dataclass(frozen=True)
class ReviewOwner:
    source: ReviewSource
    initiator: ReviewActor
    client_id: str


def target_key(target: PreparedAction | PreparedBindingBatch) -> str:
    if isinstance(target, PreparedMappingReset):
        return "provider_group_mappings:singleton"
    if isinstance(target, PreparedBindingDeletion):
        return f"binding:{target.connector_id}:http:{target.target_id}"
    if isinstance(target, PreparedBindingBatch):
        return f"binding_batch:{target.connector_id}"
    if isinstance(target, PreparedGroupDeletion):
        return "group:" + target.group.group_id
    if isinstance(target, PreparedNamespaceDeletion):
        return f"namespace:{target.details.policy.id}"
    if isinstance(target, SourceDeletionTarget):
        return f"skill_source:{target.source_id}"
    return target.connector_id


class _Binding(AdministratorModel):
    source: ReviewSource = "mcp"
    initiator: ReviewActor
    client_id: str
    challenge_digest: str
    decision: ProcessingClaim | RecordedDecision | Literal["undecided"]

    @property
    def owner(self) -> ReviewOwner:
        return ReviewOwner(self.source, self.initiator, self.client_id)


class ConnectorPayload(_Binding):
    purpose: Literal["admin_delete_connector:v1"]
    target: PreparedConnectorDeletion
    review: Review

    def matches_target(self) -> bool:
        return self.review.target == ReviewTarget.from_prepared(self.target)

    def receipt(self) -> Receipt:
        connector = Connector(connector_kind=self.target.connector_kind, connector_id=self.target.connector_id)
        return Receipt(connector=connector, deleted=True)


class GroupPayload(_Binding):
    purpose: Literal["admin_delete_group:v1"]
    target: PreparedGroupDeletion
    review: GroupReview

    def matches_target(self) -> bool:
        return self.review.target == GroupReviewTarget.from_prepared(self.target)

    def receipt(self) -> GroupReceipt:
        return GroupReceipt(group_id=self.target.group.group_id, deleted=True)


class NamespacePayload(_Binding):
    purpose: Literal["admin_delete_namespace:v1"]
    target: PreparedNamespaceDeletion
    review: NamespaceReview

    def matches_target(self) -> bool:
        return self.review.target == NamespaceReviewTarget.from_prepared(self.target)

    def receipt(self) -> NamespaceReceipt:
        return NamespaceReceipt(namespace_id=self.target.details.policy.id, deleted=True)


class SkillSourcePayload(_Binding):
    purpose: Literal["admin_delete_skill_source:v1"]
    target: SourceDeletionTarget
    review: SkillSourceReview

    def matches_target(self) -> bool:
        return self.review.target == SkillSourceReviewTarget.from_prepared(self.target)

    def receipt(self) -> SkillSourceReceipt:
        return SkillSourceReceipt(source_id=self.target.source_id, deleted=True)


class MappingResetPayload(_Binding):
    purpose: Literal["admin_reset_provider_group_mappings:v1"]
    source: ReviewSource
    target: PreparedMappingReset
    review: MappingResetReview

    def matches_target(self) -> bool:
        return (
            self.review.target == self.target.override
            and self.review.consequences == consequences(self.target)
            and (self.source != "workspace" or not self.client_id)
            and (self.review.mechanism != "form_confirmation" or not isinstance(self.decision, RecordedDecision)
                 or self.decision.actor == self.initiator)
        )

    def receipt(self) -> EffectiveProviderGroupMappings:
        return snapshot(SettingsNotConfigured.UNSET)


class BindingPayload(_Binding):
    purpose: Literal["admin_delete_portable_target_binding:v1"]
    source: Literal["mcp"]
    target: PreparedBindingDeletion
    review: BindingReview

    def matches_target(self) -> bool:
        return (
            self.review.target == BindingReviewTarget.from_prepared(self.target)
            and self.review.consequences == consequences(self.target)
            and (self.review.mechanism != "form_confirmation" or not isinstance(self.decision, RecordedDecision)
                 or self.decision.actor == self.initiator)
        )

    def receipt(self) -> BindingReceipt:
        target = self.review.target
        return BindingReceipt(connector=target.connector, target=target.target, deleted=True)


class BindingBatchPayload(_Binding):
    purpose: Literal["workspace_save_portable_bindings:v1"]
    source: Literal["workspace"]
    client_id: Literal[""]
    challenge_digest: Literal[""]
    target: PreparedBindingBatch
    review: BindingBatchReview

    def matches_target(self) -> bool:
        return (
            self.review.target == BindingBatchTarget.from_prepared(self.target)
            and self.review.consequences == consequences(self.target)
            and (not isinstance(self.decision, RecordedDecision) or (
                self.decision.actor == self.initiator and (
                    (self.decision.decision == ReviewDecision.CANCEL and self.review.status == "cancelled")
                    or (self.decision.decision == ReviewDecision.APPROVE and self.review.status in ("completed", "stale", "expired", "invalid"))
                )
            ))
        )

    def receipt(self) -> BindingBatchReceipt:
        return BindingBatchReceipt(**self.review.target.model_dump(), saved=True)


ActionPayload = ConnectorPayload | GroupPayload | NamespacePayload | SkillSourcePayload | BindingPayload | MappingResetPayload
type StoredPayload = Annotated[ActionPayload | BindingBatchPayload, DiscriminatorField(discriminator="purpose")]


class ReviewPayload(RootModel[StoredPayload]):
    model_config = ConfigDict(frozen=True)


class ReviewKey(AdministratorModel):
    interaction_id: str


class ReviewRow(ReviewKey):
    payload: ReviewPayload
    expires_at: int
    target_key: str

    @property
    def action(self) -> StoredPayload:
        return self.payload.root

    @property
    def deletion(self) -> ActionPayload:
        if isinstance(self.action, BindingBatchPayload):
            raise ValueError("Workspace configuration is not a deletion interaction")
        return self.action

    @model_validator(mode="after")
    def validate_binding(self) -> Self:
        action = self.action
        review = action.review
        pending = not isinstance(action.decision, RecordedDecision)
        if (
            self.interaction_id != str(review.interaction_id)
            or self.expires_at != review.expires_at.timestamp()
            or self.target_key != target_key(action.target)
            or not action.matches_target()
            or review.receipt != (action.receipt() if review.status == "completed" else None)
            or (review.status == "pending") != pending
            or (review.status == "completed" and not (
                isinstance(action.decision, RecordedDecision) and action.decision.decision == ReviewDecision.APPROVE
            ))
            or (isinstance(action.decision, ProcessingClaim) and not action.challenge_digest and not isinstance(action, BindingBatchPayload))
            or (action.challenge_digest and review.mechanism != "form_confirmation")
            or (action.source == "workspace" and review.mechanism != "browser_review")
        ):
            raise ValueError("Inconsistent deletion review binding")
        return self


_IDENTITY = TableIdentity("administrator_action_reviews")
INTERACTION_ID = Field[ReviewRow, str](_IDENTITY, "interaction_id", TextCodec())
_PAYLOAD = Field[ReviewRow, ReviewPayload](_IDENTITY, "payload", PydanticJsonCodec(ReviewPayload))
EXPIRES_AT = Field[ReviewRow, int](_IDENTITY, "expires_at", IntegerCodec())
TARGET_KEY = Field[ReviewRow, str](_IDENTITY, "target_key", TextCodec())
ACTION_REVIEWS = Table(
    _IDENTITY,
    RowCodec(ReviewRow, cast(tuple[Field[ReviewRow, object], ...], (INTERACTION_ID, _PAYLOAD, EXPIRES_AT, TARGET_KEY))),
    KeyCodec(ReviewKey, cast(tuple[Field[ReviewRow, object], ...], (INTERACTION_ID,))),
)
