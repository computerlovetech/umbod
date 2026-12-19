from typing import Literal
from uuid import UUID

from mcp.types import InputRequiredResult
from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.models import AdministratorModel
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace, NamespaceWriteResult, SaveSharedNamespace, SaveSharedNamespaceDescription,
    SharedNamespaceView, UnknownNamespaceGroup,
)
from umbod.core.responses import RetryAdvice
from umbod.mcp.administrator.namespace_deletion import DeleteNamespace
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.tools.errors import operation_rejected


class CreateNamespace(OperationInput):
    operation: Literal["create_namespace"] = Field(
        description="Create a shared namespace."
    )
    namespace: CreateSharedNamespace = Field(
        description="Supply a namespace name and the initial list of group grants, with no "
        "duplicate group IDs. Use an empty list for no group grants."
    )


class UpdateNamespace(OperationInput):
    operation: Literal["update_namespace"] = Field(
        description="Update an existing shared namespace."
    )
    namespace_id: UUID = Field(
        description="Shared namespace UUID returned by list_namespaces, not its root node ID."
    )
    namespace: SaveSharedNamespaceDescription | SaveSharedNamespace = Field(
        description="Supply the current namespace revision as expected_revision, the desired name, "
        "and the full replacement list of group grants. Unlisted group grants are removed; "
        "an empty list removes all group grants. To leave the description unchanged, omit both "
        "description and expected_root_revision. To change it, supply both description "
        "(empty string clears it) and the current root_revision as expected_root_revision."
    )


class DeletedNamespace(AdministratorModel):
    namespace_id: UUID
    deleted: Literal[True]


async def delete(
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeleteNamespace,
) -> DeletedNamespace | InputRequiredResult:
    result = await services.namespace_deletion.delete(principal, request)
    if isinstance(result, InputRequiredResult):
        return result
    return DeletedNamespace(namespace_id=request.namespace_id, deleted=True)


def _namespace_written(result: NamespaceWriteResult) -> SharedNamespaceView:
    if isinstance(result, UnknownNamespaceGroup):
        raise operation_rejected(
            "namespace_invalid",
            "Check the namespace name and registered group assignments.",
            RetryAdvice.AFTER_CORRECTION,
        )
    return result


async def create(services: AdministratorServices, principal: AdministratorPrincipal, request: CreateNamespace) -> SharedNamespaceView:
    return _namespace_written(await services.changes.create_namespace(principal, request.namespace))


async def update(services: AdministratorServices, principal: AdministratorPrincipal, request: UpdateNamespace) -> SharedNamespaceView:
    return _namespace_written(await services.changes.update_namespace(principal, request.namespace_id, request.namespace))


_RECOVERY = "The namespace change may have committed. Call admin_discover with request.operation list_namespaces and check the namespace and revisions before retrying."
OPERATIONS = (
    change(create, "Supply the namespace name and group grants.", interaction=Interaction.REVERSIBLE, recovery=_RECOVERY),
    change(update, "Replace the full group list with expected_revision. To change a namespace description, also send "
           "expected_root_revision; omit both description fields to preserve it, or send an empty description to clear it.",
           interaction=Interaction.REVERSIBLE, recovery=_RECOVERY),
    change(delete, "Use the UUID, revision and root_revision from list_namespaces. Only empty shared namespaces "
           "without active uploads can be deleted. Requires human confirmation via MCP elicitation; "
           "use the admin UI if unavailable.",
           interaction=Interaction.CONFIRM, recovery=_RECOVERY),
)
