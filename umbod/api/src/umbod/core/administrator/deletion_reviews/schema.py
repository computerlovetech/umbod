from dataclasses import dataclass
from typing import Annotated, Literal, Self, cast

from pydantic import ConfigDict, Field as DiscriminatorField, RootModel, UUID4, model_validator

from umbod.core.administrator.connector_deletion import PreparedConnectorDeletion
from umbod.core.administrator.models import AdministratorModel
from umbod.core.filesystem.namespaces import PreparedNamespaceDeletion
from umbod.core.groups import PreparedGroupDeletion
from umbod.core.persistence import (
    Field, IntegerCodec, KeyCodec, PydanticJsonCodec, RowCodec, Table, TableIdentity, TextCodec,
)

from .models import (
    Connector, GroupReceipt, GroupReview, GroupReviewTarget, NamespaceReceipt, NamespaceReview, NamespaceReviewTarget,
    PreparedDeletion, Receipt, Review, ReviewActor, ReviewDecision, ReviewTarget,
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


def target_key(target: PreparedDeletion) -> str:
    if isinstance(target, PreparedGroupDeletion):
        return "group:" + target.group.group_id
    if isinstance(target, PreparedNamespaceDeletion):
        return f"namespace:{target.details.policy.id}"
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


type ActionPayload = Annotated[ConnectorPayload | GroupPayload | NamespacePayload, DiscriminatorField(discriminator="purpose")]


class ReviewPayload(RootModel[ActionPayload]):
    model_config = ConfigDict(frozen=True)


class ReviewKey(AdministratorModel):
    interaction_id: str


class ReviewRow(ReviewKey):
    payload: ReviewPayload
    expires_at: int
    target_key: str

    @property
    def action(self) -> ActionPayload:
        return self.payload.root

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
            or (isinstance(action.decision, ProcessingClaim) and not action.challenge_digest)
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
DELETION_REVIEWS = Table(
    _IDENTITY,
    RowCodec(ReviewRow, cast(tuple[Field[ReviewRow, object], ...], (INTERACTION_ID, _PAYLOAD, EXPIRES_AT, TARGET_KEY))),
    KeyCodec(ReviewKey, cast(tuple[Field[ReviewRow, object], ...], (INTERACTION_ID,))),
)
