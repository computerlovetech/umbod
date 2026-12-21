from typing import Literal, Self, cast

from pydantic import UUID4, model_validator

from umbod.core.administrator.connector_deletion import PreparedConnectorDeletion
from umbod.core.administrator.models import AdministratorModel
from umbod.core.persistence import (
    Field, IntegerCodec, KeyCodec, PydanticJsonCodec, RowCodec, Table, TableIdentity, TextCodec,
)

from .models import Review, ReviewActor, ReviewDecision, ReviewTarget


class ProcessingClaim(AdministratorModel):
    owner: UUID4


class RecordedDecision(AdministratorModel):
    actor: ReviewActor
    decided_at: int
    decision: ReviewDecision


type ReviewSource = Literal["mcp", "workspace"]


class ReviewPayload(AdministratorModel):
    source: ReviewSource = "mcp"
    purpose: Literal["admin_delete_connector:v1"]
    initiator: ReviewActor
    client_id: str
    challenge_digest: str
    target: PreparedConnectorDeletion
    review: Review
    decision: ProcessingClaim | RecordedDecision | Literal["undecided"]


class ReviewKey(AdministratorModel):
    interaction_id: str


class ReviewRow(ReviewKey):
    payload: ReviewPayload
    expires_at: int
    connector_id: str

    @model_validator(mode="after")
    def validate_binding(self) -> Self:
        review = self.payload.review
        pending = self.payload.decision == "undecided" or isinstance(self.payload.decision, ProcessingClaim)
        if (
            self.interaction_id != str(review.interaction_id)
            or self.expires_at != review.expires_at.timestamp()
            or self.connector_id != review.target.connector_id
            or review.target != ReviewTarget.from_prepared(self.payload.target)
            or (review.status == "pending") != pending
            or (isinstance(self.payload.decision, ProcessingClaim) and (
                review.mechanism != "form_confirmation" or not self.payload.challenge_digest
            ))
        ):
            raise ValueError("Inconsistent deletion review binding")
        return self


_IDENTITY = TableIdentity("connector_deletion_reviews")
INTERACTION_ID = Field[ReviewRow, str](_IDENTITY, "interaction_id", TextCodec())
_PAYLOAD = Field[ReviewRow, ReviewPayload](_IDENTITY, "payload", PydanticJsonCodec(ReviewPayload))
EXPIRES_AT = Field[ReviewRow, int](_IDENTITY, "expires_at", IntegerCodec())
CONNECTOR_ID = Field[ReviewRow, str](_IDENTITY, "connector_id", TextCodec())
DELETION_REVIEWS = Table(
    _IDENTITY,
    RowCodec(ReviewRow, cast(tuple[Field[ReviewRow, object], ...], (INTERACTION_ID, _PAYLOAD, EXPIRES_AT, CONNECTOR_ID))),
    KeyCodec(ReviewKey, cast(tuple[Field[ReviewRow, object], ...], (INTERACTION_ID,))),
)
