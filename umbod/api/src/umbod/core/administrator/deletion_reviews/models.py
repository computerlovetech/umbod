from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, UUID4

from umbod.core.administrator.connector_deletion import DeletableKind, PreparedConnectorDeletion
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.administrator.models import AdministratorModel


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


class Review(AdministratorModel):
    interaction_id: UUID4
    operation: Literal["delete_connector"]
    mechanism: Literal["form_confirmation", "embedded_review", "browser_review"]
    status: Literal["pending", "completed", "declined", "cancelled", "expired", "stale", "invalid", "indeterminate"]
    expires_at: AwareDatetime
    target: ReviewTarget
    consequences: tuple[str, ...]
    mutation: Literal["not_started", "completed", "unknown"]
    next_action: Literal["await_decision", "inspect_before_retry", "new_request", "none"]
    receipt: Receipt | None


@dataclass(frozen=True)
class Attempt:
    interaction_id: UUID
    target: PreparedConnectorDeletion
    mechanism: Mechanism
    review: Review


@dataclass(frozen=True)
class Reservation:
    attempt: Attempt
    created: bool


def consequences(target: PreparedConnectorDeletion) -> tuple[str, ...]:
    if target.connector_kind == "portable":
        effect = "This removes the managed deployment, HTTP bindings and saved authentication, not the source draft."
    elif target.personal:
        effect = "This removes all users’ saved connections, credentials and personal tool settings for this connector."
    else:
        effect = "This removes shared credentials and the discovered catalog from Umbod, not the remote server."
    return "Access will stop and saved configuration, activation and invocation policies will be lost.", effect
