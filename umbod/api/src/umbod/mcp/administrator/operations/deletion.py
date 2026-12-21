from typing import Literal

from mcp.types import InputRequiredResult
from pydantic import AwareDatetime, UUID4

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.connector_deletion import DeletionRejected
from umbod.core.administrator.deletion_reviews import ActionReview, GroupReview, NamespaceReceipt, NamespaceReview
from umbod.core.administrator.deletion_reviews.models import GroupReceipt
from umbod.core.administrator.models import AdministratorModel
from umbod.core.filesystem.namespaces import NamespaceDeletionCode, NamespaceDeletionRejection
from umbod.core.groups import GroupDeletionRejection
from umbod.core.responses import RetryAdvice, ToolNotice
from umbod.mcp.administrator.deletion_targets import DeletableConnector, DeleteConnector, DeleteGroup, DeleteNamespace, DeletionRequest
from umbod.mcp.administrator.group_operations import group_rejection
from umbod.mcp.administrator.human_interaction import REVIEW_FAILURES, DeletionInteraction, InvalidContinuation, Unconfirmed
from umbod.mcp.administrator.registry import Interaction, change
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.administrator.setup_app import SETUP_APP_URI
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
_NAMESPACE_REJECTIONS: dict[NamespaceDeletionCode, str] = {
    "namespace_not_found": "Shared namespace not found. Check the UUID with list_namespaces.",
    "namespace_revision_conflict": "Namespace policy changed. Review the current revision and grants with list_namespaces.",
    "namespace_root_revision_conflict": "Namespace root changed. Review the description and root_revision with list_namespaces.",
    "namespace_not_empty": "The namespace contains files or folders. Review its contents before requesting deletion again.",
    "namespace_active_uploads": "Wait for active uploads to finish or expire, then review the namespace contents.",
    "namespace_unavailable": "Namespace deletion checks are unavailable. Check the filesystem configuration.",
}
_CONFIRMATION_GUIDANCE = (
    "Requires direct human confirmation via elicitation, secure App or authenticated browser. "
    "For waiting_for_user, use admin_inspect.read_interaction; never resubmit to check status."
)


def _recovery(inventory: str) -> str:
    return (
        f"Check admin_inspect.read_interaction with the interaction_id if available and inspect {inventory}. "
        "Never retry deletion automatically."
    )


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


def _denied(request: DeletionRequest, message: str) -> BuiltinToolRejected:
    operation_rejected_before_work()
    return operation_rejected(f"{request.error_prefix}_approval_denied", message, RetryAdvice.NEVER)


def _unconfirmed(request: DeletionRequest, review: ActionReview) -> BuiltinToolRejected:
    operation_started()
    return operation_rejected(
        f"{request.error_prefix}_unconfirmed",
        f"Deletion outcome uncertain for interaction {review.interaction_id}. {_recovery(request.inventory)}",
        RetryAdvice.INSPECT_BEFORE_RETRY,
    )


def _handoff(interaction: DeletionInteraction, review: ActionReview) -> BrowserReview | EmbeddedReview:
    reference = review.interaction_id
    destination = interaction.presentation.present(review.mechanism, reference)
    if destination == SETUP_APP_URI:
        handoff = EmbeddedReview(
            status="waiting_for_user", interaction_id=reference, expires_at=review.expires_at,
            mechanism="embedded_review", resource_uri=destination,
        )
    elif destination is not None:
        handoff = BrowserReview(
            status="waiting_for_user", interaction_id=reference, expires_at=review.expires_at,
            mechanism="browser_review", review_url=destination,
        )
    else:
        raise operation_rejected(
            f"{interaction.request.error_prefix}_pending",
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


async def _delete[Receipt: AdministratorModel](
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeletionRequest,
    receipt: type[Receipt],
) -> Receipt | BrowserReview | EmbeddedReview | InputRequiredResult:
    operation_rejected_before_work()
    try:
        interaction = DeletionInteraction.current(services.deletion, principal, request)
        result = await interaction.begin()
    except ConfirmationUnavailable:
        raise operation_rejected(
            f"{request.error_prefix}_approval_unavailable", "A secure direct administrator confirmation is required.",
            RetryAdvice.NEVER,
        ) from None
    except REVIEW_FAILURES:
        raise operation_rejected(
            f"{request.error_prefix}_unconfirmed", _recovery(request.inventory), RetryAdvice.INSPECT_BEFORE_RETRY,
        ) from None
    if isinstance(result, DeletionRejected):
        raise operation_rejected(result.value, _REJECTIONS[result], RetryAdvice.AFTER_CORRECTION)
    if isinstance(result, GroupDeletionRejection):
        raise group_rejection(result)
    if isinstance(result, NamespaceDeletionRejection):
        raise operation_rejected(result.code, _NAMESPACE_REJECTIONS[result.code], RetryAdvice.AFTER_CORRECTION)
    if isinstance(result, InvalidContinuation):
        raise _denied(request, "Invalid or expired confirmation. Do not replay or modify confirmation state.")
    if isinstance(result, Unconfirmed):
        raise _unconfirmed(request, result.attempt.review)
    if isinstance(result, InputRequiredResult):
        return result
    return _review_result(interaction, result, receipt)


def _review_result[Receipt: AdministratorModel](
    interaction: DeletionInteraction, result: ActionReview, receipt: type[Receipt],
) -> Receipt | BrowserReview | EmbeddedReview:
    request = interaction.request
    if result.operation != request.operation:
        raise _unconfirmed(request, result)
    if result.status == "pending":
        return _handoff(interaction, result)
    if result.status == "completed" and result.receipt is not None:
        operation_completed()
        return receipt.model_validate(result.receipt.model_dump())
    if result.mutation == "unknown":
        raise _unconfirmed(request, result)
    if isinstance(result, (GroupReview, NamespaceReview)) and result.status == "stale" and isinstance(result.rejection, str):
        operation_rejected_before_work()
        reason = "Group deletion was not applied." if isinstance(result, GroupReview) else _NAMESPACE_REJECTIONS[result.rejection]
        raise operation_rejected(
            result.rejection, f"{reason} Check admin_inspect.read_interaction with interaction_id "
            f"{result.interaction_id}. Never retry automatically. "
            "Only a new explicit user request can initiate a new deletion.", RetryAdvice.NEVER,
        )
    raise _denied(
        request, f"Deletion {result.status}. Inspect admin_inspect.read_interaction with interaction_id "
        f"{result.interaction_id}. Only a new explicit user request can initiate a new deletion."
    )


async def delete_connector(
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeleteConnector,
) -> DeletedConnector | BrowserReview | EmbeddedReview | InputRequiredResult:
    return await _delete(services, principal, request, DeletedConnector)


async def delete_group(
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeleteGroup,
) -> GroupReceipt | BrowserReview | EmbeddedReview | InputRequiredResult:
    return await _delete(services, principal, request, GroupReceipt)


async def delete_namespace(
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeleteNamespace,
) -> NamespaceReceipt | BrowserReview | EmbeddedReview | InputRequiredResult:
    return await _delete(services, principal, request, NamespaceReceipt)


OPERATIONS = (
    change(delete_connector, "Use an exact downstream_mcp or portable reference from list_connectors. Remove grants separately. "
           "Deletion removes saved configuration and credentials, including all users’ connections for personal connectors. "
           + _CONFIRMATION_GUIDANCE, interaction=Interaction.CONFIRM, recovery=_recovery(DeleteConnector.inventory)),
    change(delete_group, "Use the exact ID and current revision from list_groups. Removes the unused, unmapped Umbod group "
           "and its exposure overrides, not the identity provider group. "
           + _CONFIRMATION_GUIDANCE, interaction=Interaction.CONFIRM, recovery=_recovery(DeleteGroup.inventory)),
    change(delete_namespace, "Use the UUID, revision and root_revision from list_namespaces. Only empty shared namespaces "
           "without active uploads can be deleted. Removes the root, description and all group grants. "
           + _CONFIRMATION_GUIDANCE, interaction=Interaction.CONFIRM, recovery=_recovery(DeleteNamespace.inventory)),
)
