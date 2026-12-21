from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import MISSING, AwareDatetime, Field, UUID4, field_validator, model_validator

from umbod.core.administrator.connector_deletion import DeletableKind, PreparedConnectorDeletion
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.administrator.models import AdministratorModel
from umbod.core.filesystem.namespaces import NamespaceDeletionCode, PreparedNamespaceDeletion
from umbod.core.groups import GroupDeletionCode, GroupRevision, PreparedGroupDeletion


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


class NamespaceReceipt(AdministratorModel):
    namespace_id: UUID
    deleted: Literal[True]

    @field_validator("deleted", mode="before")
    @classmethod
    def validate_deleted(cls, value: object) -> Literal[True]:
        if value is not True:
            raise ValueError("Deletion must be confirmed")
        return True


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


type ActionReview = Review | GroupReview | NamespaceReview
type PreparedDeletion = PreparedConnectorDeletion | PreparedGroupDeletion | PreparedNamespaceDeletion


@dataclass(frozen=True)
class Attempt:
    interaction_id: UUID
    target: PreparedDeletion
    mechanism: Mechanism
    review: ActionReview


@dataclass(frozen=True)
class Reservation:
    attempt: Attempt
    created: bool


def consequences(target: PreparedDeletion) -> tuple[str, ...]:
    if isinstance(target, PreparedGroupDeletion):
        return (
            "This permanently deletes the Umbod group and its group exposure overrides.",
            "The upstream identity provider group is not deleted.",
        )
    if isinstance(target, PreparedNamespaceDeletion):
        return ("This permanently deletes the shared namespace, its root, its description and all group grants.",)
    if target.connector_kind == "portable":
        effect = "This removes the managed deployment, HTTP bindings and saved authentication, not the source draft."
    elif target.personal:
        effect = "This removes all users’ saved connections, credentials and personal tool settings for this connector."
    else:
        effect = "This removes shared credentials and the discovered catalog from Umbod, not the remote server."
    return "Access will stop and saved configuration, activation and invocation policies will be lost.", effect
