import json
from typing import Annotated, Literal

from mcp.types import InputRequiredResult
from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.connector_deletion import DeletionRejected, PreparedConnectorDeletion
from umbod.core.administrator.models import AdministratorModel, PortableReference
from umbod.core.connectors.portable.managed.ports import ManagedConnectorDeletionUnconfirmed
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.responses import RetryAdvice
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change
from umbod.mcp.administrator.confirmation import CONFIRMATION_UNAVAILABLE_WITH_UI
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.connector_setup_contracts import DownstreamReference
from umbod.mcp.elicitation import ConfirmationOperation
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected


_CONFIRMATION = ConfirmationOperation(
    tool_name="admin_apply", purpose="admin_delete_connector:v1",
    request_key="admin_delete_connector_approval", nonce_prefix="admin-delete-connector",
)
_REJECTIONS = {
    DeletionRejected.MISSING: "Connector not found. Use an exact connector reference from list_connectors.",
    DeletionRejected.HAS_GRANTS: "Remove outstanding group grants explicitly before requesting connector deletion.",
    DeletionRejected.CHANGED: "The connector changed. Inspect it again before requesting fresh approval.",
}
_STORAGE_ERRORS = (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError)
_RECOVERY = "Check list_connectors and inspect the exact connector before any further action. Never retry deletion automatically."
DeletableConnector = Annotated[DownstreamReference | PortableReference, Field(discriminator="connector_kind")]


class DeleteConnector(OperationInput):
    operation: Literal["delete_connector"] = Field(
        description="Permanently delete a downstream MCP or managed portable connector after explicit human confirmation."
    )
    connector: DeletableConnector = Field(description="Exact downstream_mcp or portable reference from list_connectors.")


class DeletedConnector(AdministratorModel):
    connector: DeletableConnector
    deleted: Literal[True]


def _prompt(target: PreparedConnectorDeletion) -> str:
    label = json.dumps(target.display_name, ensure_ascii=True)
    identifier = json.dumps(target.connector_id, ensure_ascii=True)
    state = "published" if target.published else "unpublished"
    if target.connector_kind == "portable":
        effect = "This removes the managed deployment, HTTP bindings and saved authentication, not the source draft."
    elif target.personal:
        effect = "This removes all users’ saved connections, credentials and personal tool settings for this connector."
    else:
        effect = "This removes shared credentials and the discovered catalog from Umbod, not the remote server."
    return (
        f"Permanently delete the {state} {target.connector_kind} connector {label} (ID {identifier}) from Umbod? "
        f"Access will stop and saved configuration, activation and invocation policies will be lost. {effect}"
    )


def _reject(reason: DeletionRejected) -> BuiltinToolRejected:
    operation_rejected_before_work()
    return operation_rejected(reason.value, _REJECTIONS[reason], RetryAdvice.AFTER_CORRECTION)


async def delete(
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeleteConnector,
) -> DeletedConnector | InputRequiredResult:
    deletion = services.deletion
    deletion.confirmation.access.require(principal)
    operation_rejected_before_work()
    connector = request.connector
    try:
        target = await deletion.connectors.prepare(connector.connector_kind, connector.connector_id)
    except _STORAGE_ERRORS:
        raise operation_rejected(
            "connector_deletion_unavailable", "Could not verify the connector. Inspect inventory before retrying.",
            RetryAdvice.INSPECT_BEFORE_RETRY,
        ) from None
    if isinstance(target, DeletionRejected):
        raise _reject(target)
    decision = await deletion.confirmation.require(
        principal, target, operation=_CONFIRMATION, prompt=_prompt(target), error_prefix="connector_deletion",
        denial="Connector deletion requires fresh human approval. The connector was not deleted.",
        unavailable=CONFIRMATION_UNAVAILABLE_WITH_UI,
    )
    if isinstance(decision, InputRequiredResult):
        return decision
    try:
        result = await deletion.connectors.delete(target)
    except (ManagedConnectorDeletionUnconfirmed, *_STORAGE_ERRORS):
        raise operation_rejected(
            "connector_deletion_unconfirmed", _RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY,
        ) from None
    if isinstance(result, DeletionRejected):
        raise _reject(result)
    return DeletedConnector(connector=connector, deleted=True)


OPERATIONS = (
    change(delete, "Use an exact downstream_mcp or portable reference from list_connectors. Remove grants separately. "
           "Deletion removes saved configuration and credentials, including all users’ connections for personal connectors. "
           "Requires direct human confirmation via MCP elicitation. Use Administration if unavailable.",
           interaction=Interaction.CONFIRM, recovery=_RECOVERY),
)
