from typing import Annotated, Literal

from mcp.types import InputRequiredResult
from pydantic import AwareDatetime, Field, UUID4

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.connector_deletion import DeletionRejected
from umbod.core.administrator.deletion_reviews import Review
from umbod.core.administrator.models import AdministratorModel, PortableReference
from umbod.core.connectors.portable.managed.ports import ManagedConnectorDeletionUnconfirmed
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.responses import RetryAdvice, ToolNotice
from umbod.mcp.administrator.human_interaction import DeletionInteraction, InvalidContinuation, Unconfirmed
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.administrator.setup_app import SETUP_APP_URI
from umbod.mcp.connector_setup_contracts import DownstreamReference
from umbod.mcp.elicitation import ConfirmationUnavailable
from umbod.mcp.responses.progress import (
    operation_completed, operation_rejected_before_work, operation_started, operation_waiting,
)
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected


_REJECTIONS = {
    DeletionRejected.MISSING: "Connector not found. Use an exact connector reference from list_connectors.",
    DeletionRejected.HAS_GRANTS: "Remove outstanding group grants explicitly before requesting connector deletion.",
    DeletionRejected.CHANGED: "The connector changed. Inspect it again before requesting fresh approval.",
}
_RECOVERY = (
    "Check admin_inspect.read_interaction with the interaction_id if available and inspect list_connectors. "
    "Never retry deletion automatically."
)
DeletableConnector = Annotated[DownstreamReference | PortableReference, Field(discriminator="connector_kind")]


class DeleteConnector(OperationInput):
    operation: Literal["delete_connector"] = Field(
        description="Permanently delete a downstream MCP or managed portable connector after explicit human confirmation."
    )
    connector: DeletableConnector = Field(description="Exact downstream_mcp or portable reference from list_connectors.")


class DeletedConnector(AdministratorModel):
    connector: DeletableConnector
    deleted: Literal[True]


class WaitingForUser(AdministratorModel):
    status: Literal["waiting_for_user"]
    interaction_id: UUID4
    expires_at: AwareDatetime


class BrowserReview(WaitingForUser):
    mechanism: Literal["browser_review"]
    review_url: str


class EmbeddedReview(WaitingForUser):
    mechanism: Literal["embedded_review"]
    resource_uri: Literal["ui://umbod/connector-setup/index.html"]


def _denied(message: str) -> BuiltinToolRejected:
    operation_rejected_before_work()
    return operation_rejected("connector_deletion_approval_denied", message, RetryAdvice.NEVER)


def _unconfirmed(review: Review) -> BuiltinToolRejected:
    operation_started()
    return operation_rejected(
        "connector_deletion_unconfirmed", f"Deletion outcome uncertain for interaction {review.interaction_id}. {_RECOVERY}",
        RetryAdvice.INSPECT_BEFORE_RETRY,
    )


def _handoff(interaction: DeletionInteraction, review: Review) -> BrowserReview | EmbeddedReview:
    delivery = interaction.services.delivery
    reference = review.interaction_id
    if review.mechanism == "embedded_review" and delivery.embedded_eligible(interaction.call):
        handoff = EmbeddedReview(
            status="waiting_for_user", interaction_id=reference, expires_at=review.expires_at,
            mechanism="embedded_review", resource_uri=SETUP_APP_URI,
        )
    elif review.mechanism == "browser_review" and delivery.browser_eligible():
        handoff = BrowserReview(
            status="waiting_for_user", interaction_id=reference, expires_at=review.expires_at,
            mechanism="browser_review", review_url=delivery.review_url(reference),
        )
    else:
        raise operation_rejected(
            "connector_deletion_pending",
            f"An existing confirmation is pending. Use admin_inspect.read_interaction with interaction_id {reference}. "
            "Do not repeat the deletion request.", RetryAdvice.NEVER,
        )
    operation_waiting(ToolNotice(
        code="waiting_for_user",
        message=f"Deletion has not started. An administrator must review and decide. "
        f"Use admin_inspect with request.operation read_interaction and interaction_id {reference} to check the outcome. "
        "Do not repeat the deletion request.",
    ))
    return handoff


async def delete(
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeleteConnector,
) -> DeletedConnector | BrowserReview | EmbeddedReview | InputRequiredResult:
    operation_rejected_before_work()
    connector = request.connector
    try:
        interaction = DeletionInteraction.current(services.deletion, principal)
        result = await interaction.begin(connector.connector_kind, connector.connector_id)
    except ConfirmationUnavailable:
        raise operation_rejected(
            "connector_deletion_approval_unavailable", "A secure direct administrator confirmation is required.",
            RetryAdvice.NEVER,
        ) from None
    except (ManagedConnectorDeletionUnconfirmed, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
        raise operation_rejected("connector_deletion_unconfirmed", _RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY) from None
    if isinstance(result, DeletionRejected):
        raise operation_rejected(result.value, _REJECTIONS[result], RetryAdvice.AFTER_CORRECTION)
    if isinstance(result, InvalidContinuation):
        raise _denied("Invalid or expired confirmation. Do not replay or modify confirmation state.")
    if isinstance(result, Unconfirmed):
        raise _unconfirmed(result.attempt.review)
    if isinstance(result, InputRequiredResult):
        return result
    if result.status == "pending":
        return _handoff(interaction, result)
    if result.status == "completed" and result.receipt is not None:
        operation_completed()
        return DeletedConnector(connector=connector, deleted=True)
    if result.mutation == "unknown":
        raise _unconfirmed(result)
    raise _denied(
        f"Connector deletion {result.status}. Inspect admin_inspect.read_interaction with interaction_id "
        f"{result.interaction_id}. Only a new explicit user request can initiate a new deletion."
    )


OPERATIONS = (
    change(delete, "Use an exact downstream_mcp or portable reference from list_connectors. Remove grants separately. "
           "Deletion removes saved configuration and credentials, including all users’ connections for personal connectors. "
           "Requires direct human confirmation via elicitation, secure App or authenticated browser. "
           "For waiting_for_user, use admin_inspect.read_interaction; never resubmit to check status.",
           interaction=Interaction.CONFIRM, recovery=_RECOVERY),
)
