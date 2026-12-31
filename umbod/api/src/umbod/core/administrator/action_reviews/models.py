from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import MISSING, AwareDatetime, Field, UUID4, field_validator, model_validator

from umbod.core.administrator.connectors.deletion import DeletableKind, PreparedConnectorDeletion
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.administrator.models import AdministratorModel, SdkReference
from umbod.core.connectors.sdk.managed.binding_batch import PreparedBindingBatch
from umbod.core.connectors.sdk.managed.binding_deletion import (
    HTTP_REMOVAL_CONSEQUENCE, BindingFailure, PreparedBindingDeletion,
)
from umbod.core.filesystem.namespaces import NamespaceDeletionCode, PreparedNamespaceDeletion
from umbod.core.groups import GroupDeletionCode, GroupRevision, PreparedGroupDeletion
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.skills.configuration import ConfigurationVersion
from umbod.core.skills.deletion import SourceDeletionFailure, SourceDeletionTarget
from umbod.core.system_settings.ports import SettingsNotConfigured
from umbod.core.system_settings.provider_group_mappings import EffectiveProviderGroupMappings, PreparedMappingReset
from umbod.core.system_settings.provider_group_mappings.changes import snapshot


class ReviewDecision(StrEnum):
    APPROVE = "approve"
    CANCEL = "cancel"
    DECLINE = "decline"
    INVALID = "invalid"
    INDETERMINATE = "indeterminate"


@dataclass(frozen=True)
class ReviewActor:
    subject: str
    issuer: str


class Connector(AdministratorModel):
    connector_kind: DeletableKind
    connector_id: str


class ReviewTarget(Connector):
    display_name: str
    personal: bool
    published: bool

    @classmethod
    def from_prepared(cls, target: PreparedConnectorDeletion) -> "ReviewTarget":
        return cls(
            connector_kind=target.connector_kind, connector_id=target.connector_id, display_name=target.display_name,
            personal=target.personal, published=target.published,
        )


class Receipt(AdministratorModel):
    connector: Connector
    deleted: Literal[True]


class GroupReviewTarget(AdministratorModel):
    group_id: str
    label: str
    revision: GroupRevision

    @classmethod
    def from_prepared(cls, target: PreparedGroupDeletion) -> "GroupReviewTarget":
        group = target.group
        return cls(group_id=group.group_id, label=group.label, revision=group.revision)


class GroupReceipt(AdministratorModel):
    group_id: str
    deleted: Literal[True]


class NamespaceReviewTarget(AdministratorModel):
    namespace_id: UUID
    name: str
    revision: int = Field(strict=True, ge=1)
    root_revision: int = Field(strict=True, ge=1)

    @classmethod
    def from_prepared(cls, target: PreparedNamespaceDeletion) -> Self:
        details = target.details
        policy = details.policy
        return cls(namespace_id=policy.id, name=policy.name, revision=policy.revision, root_revision=details.root_revision)


class SkillSourceReviewTarget(AdministratorModel):
    source_id: UUID
    name: str
    configuration_version: ConfigurationVersion
    publication_version: int = Field(strict=True, ge=0)
    pending: UUID | Literal["none"]
    grant_count: int = Field(strict=True, ge=0)

    @classmethod
    def from_prepared(cls, target: SourceDeletionTarget) -> Self:
        return cls.model_validate(target, from_attributes=True)


class _ConfirmedDeletion(AdministratorModel):
    deleted: Literal[True]

    @field_validator("deleted", mode="before")
    @classmethod
    def validate_deleted(cls, value: object) -> Literal[True]:
        if value is not True:
            raise ValueError("Deletion must be confirmed")
        return True


class NamespaceReceipt(_ConfirmedDeletion):
    namespace_id: UUID


class SkillSourceReceipt(_ConfirmedDeletion):
    source_id: UUID


class ReviewState(AdministratorModel):
    interaction_id: UUID4
    mechanism: Literal["form_confirmation", "embedded_review", "browser_review"]
    status: Literal["pending", "completed", "declined", "cancelled", "expired", "stale", "invalid", "indeterminate"]
    expires_at: AwareDatetime
    consequences: tuple[str, ...]
    mutation: Literal["not_started", "completed", "unknown"]
    next_action: Literal["await_decision", "inspect_before_retry", "new_request", "none"]


class Review(ReviewState):
    operation: Literal["delete_connector"]
    target: ReviewTarget
    receipt: Receipt | None


class GroupReview(ReviewState):
    operation: Literal["delete_group"]
    target: GroupReviewTarget
    receipt: GroupReceipt | None
    rejection: GroupDeletionCode | MISSING = MISSING

    @model_validator(mode="after")
    def validate_rejection(self) -> Self:
        if self.rejection is not MISSING and self.status != "stale":
            raise ValueError("Only stale group reviews can include a rejection")
        return self


class NamespaceReview(ReviewState):
    operation: Literal["delete_namespace"]
    target: NamespaceReviewTarget
    receipt: NamespaceReceipt | None
    rejection: NamespaceDeletionCode | MISSING = MISSING

    @model_validator(mode="after")
    def validate_rejection(self) -> Self:
        if self.rejection is not MISSING and self.status != "stale":
            raise ValueError("Only stale namespace reviews can include a rejection")
        return self


class SkillSourceReview(ReviewState):
    operation: Literal["delete_skill_source"]
    target: SkillSourceReviewTarget
    receipt: SkillSourceReceipt | None
    rejection: SourceDeletionFailure | MISSING = MISSING

    @model_validator(mode="after")
    def validate_rejection(self) -> Self:
        if (self.rejection is not MISSING) != (self.status == "stale"):
            raise ValueError("Only stale skill source reviews require a rejection")
        return self


class BindingTarget(AdministratorModel):
    kind: Literal["http"]
    target_id: str


class BindingReviewTarget(AdministratorModel):
    connector: SdkReference
    target: BindingTarget
    active_revision_id: UUID
    binding_version: UUID

    @classmethod
    def from_prepared(cls, target: PreparedBindingDeletion) -> Self:
        return cls(
            connector=SdkReference(connector_kind="sdk", connector_id=sdk_permission_id(target.connector_id)),
            target=BindingTarget(kind="http", target_id=target.target_id),
            active_revision_id=target.active_revision_id, binding_version=target.version,
        )


class BindingReceipt(_ConfirmedDeletion):
    connector: SdkReference
    target: BindingTarget


class BindingBatchTarget(AdministratorModel):
    connector_id: UUID
    active_revision_id: UUID
    removed: tuple[str, ...]
    updated: tuple[str, ...]
    settings: Literal["unchanged", "replace"]

    @classmethod
    def from_prepared(cls, target: PreparedBindingBatch) -> Self:
        return cls.model_validate(target, from_attributes=True)


class BindingBatchReceipt(BindingBatchTarget):
    saved: Literal[True]

    @field_validator("saved", mode="before")
    @classmethod
    def validate_saved(cls, value: object) -> Literal[True]:
        if value is not True:
            raise ValueError("Save must be confirmed")
        return True


class _CheckedOutcome(ReviewState):
    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        expected = {
            "pending": ("not_started", "await_decision"),
            "indeterminate": ("unknown", "inspect_before_retry"),
            "completed": ("completed", "none"),
        }.get(self.status, ("not_started", "new_request"))
        if (self.mutation, self.next_action) != expected:
            raise ValueError("Inconsistent review outcome")
        return self


class MappingResetReview(_CheckedOutcome):
    operation: Literal["reset_provider_group_mappings"]
    target: EffectiveProviderGroupMappings
    receipt: EffectiveProviderGroupMappings | None
    rejection: Literal["provider_group_mappings_revision_conflict"] | MISSING = MISSING

    @model_validator(mode="after")
    def validate_reset(self) -> Self:
        if self.target != snapshot(self.target.mappings):
            raise ValueError("Expected the exact saved mapping override")
        if self.receipt != (snapshot(SettingsNotConfigured.UNSET) if self.status == "completed" else None):
            raise ValueError("Only completed resets require a built-in default receipt")
        if (self.rejection is not MISSING) != (self.status == "stale"):
            raise ValueError("Only stale mapping resets require a revision conflict")
        return self


class _BindingState(_CheckedOutcome):
    rejection: BindingFailure | MISSING = MISSING

    @model_validator(mode="after")
    def validate_rejection(self) -> Self:
        if self.rejection is not MISSING and self.status != "stale":
            raise ValueError("Only stale binding reviews can include a rejection")
        return self


class BindingReview(_BindingState):
    operation: Literal["delete_sdk_target_binding"]
    target: BindingReviewTarget
    receipt: BindingReceipt | None


class BindingBatchReview(_BindingState):
    operation: Literal["save_sdk_bindings"]
    mechanism: Literal["browser_review"]
    target: BindingBatchTarget
    receipt: BindingBatchReceipt | None


type ActionReview = Review | GroupReview | NamespaceReview | SkillSourceReview | BindingReview | MappingResetReview
type StoredReview = ActionReview | BindingBatchReview
type PreparedAction = (
    PreparedConnectorDeletion | PreparedGroupDeletion | PreparedNamespaceDeletion | SourceDeletionTarget | PreparedBindingDeletion
    | PreparedMappingReset
)


@dataclass(frozen=True)
class Attempt:
    interaction_id: UUID
    target: PreparedAction
    mechanism: Mechanism
    review: ActionReview


@dataclass(frozen=True)
class Reservation:
    attempt: Attempt
    created: bool


def _binding_consequences(target: PreparedBindingDeletion | PreparedBindingBatch) -> tuple[str, ...]:
    effects: list[str] = []
    if isinstance(target, PreparedBindingBatch):
        if target.settings == "replace":
            effects.append("This replaces the connector settings with the reviewed values.")
        if target.updated:
            effects.append("This saves or replaces the selected HTTP destinations and authentication.")
    if isinstance(target, PreparedBindingDeletion) or target.removed:
        effects.extend((
            HTTP_REMOVAL_CONSEQUENCE,
            "The connector will not be ready until all removed bindings are configured again.",
        ))
    return (*effects, "Target declarations and publication are unchanged.")


def consequences(target: PreparedAction | PreparedBindingBatch) -> tuple[str, ...]:
    if isinstance(target, PreparedMappingReset):
        return (
            "This permanently removes the saved override and restores the built-in default of no mappings.",
            "Users may lose access granted through mapped groups. Groups, grants and administrator membership are unchanged.",
        )
    if isinstance(target, (PreparedBindingDeletion, PreparedBindingBatch)):
        return _binding_consequences(target)
    if isinstance(target, PreparedGroupDeletion):
        return (
            "This permanently deletes the Umbod group and its group exposure overrides.",
            "The upstream identity provider group is not deleted.",
        )
    if isinstance(target, PreparedNamespaceDeletion):
        effects = ("This permanently deletes the shared namespace, its root, its description and all group grants.",)
        if target.managed_grant_count:
            return (*effects, f"Direct managed assignments removed: {target.managed_grant_count}.")
        return effects
    if isinstance(target, SourceDeletionTarget):
        return (
            "This permanently deletes the source configuration, pending preview, published snapshot and skill grants.",
            "Users lose access to these skills. Upstream content and saved connections are unchanged.",
        )
    if target.connector_kind == "sdk":
        effect = "This removes the managed deployment, HTTP bindings and saved authentication, not the source draft."
    elif target.personal:
        effect = "This removes all users’ saved connections, credentials and personal tool settings for this connector."
    else:
        effect = "This removes shared credentials and the discovered catalog from Umbod, not the remote server."
    return "Access will stop and saved configuration, activation and invocation policies will be lost.", effect
