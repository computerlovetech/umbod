from typing import Literal
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace, NamespaceWriteResult, SaveSharedNamespace, SaveSharedNamespaceDescription,
    SharedNamespaceView, UnknownNamespaceGroup,
)
from umbod.core.responses import RetryAdvice
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.principal import current_administrator_is_verified
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.administrator.registry import Interaction, change
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.tools.errors import operation_rejected


class CreateNamespace(OperationInput):
    operation: Literal["create_namespace"] = Field(
        description="Create a shared namespace."
    )
    namespace: CreateSharedNamespace = Field(
        description="Supply a name and optional description and access_changes for registered groups."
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
        "and optional access_changes. Unlisted grants are preserved. "
        "To leave the description unchanged, omit both "
        "description and expected_root_revision. To change it, supply both description "
        "(empty string clears it) and the current root_revision as expected_root_revision."
    )


def _require_verified_changes(command: CreateSharedNamespace | SaveSharedNamespace) -> None:
    if command.access_changes and not current_administrator_is_verified():
        operation_rejected_before_work()
        raise operation_rejected(
            "verified_administrator_required", "Sign in with a verified administrator account to change namespace access.",
            RetryAdvice.AFTER_CORRECTION,
        )


def _namespace_written(result: NamespaceWriteResult) -> SharedNamespaceView:
    if isinstance(result, UnknownNamespaceGroup):
        operation_rejected_before_work()
        raise operation_rejected(
            "group_instance_changed",
            "The group registration changed or no longer exists. Review read_group_grants and list_namespaces before editing.",
            RetryAdvice.AFTER_CORRECTION,
        )
    return result


async def create(services: AdministratorServices, principal: AdministratorPrincipal, request: CreateNamespace) -> SharedNamespaceView:
    _require_verified_changes(request.namespace)
    return _namespace_written(await services.changes.create_namespace(principal, request.namespace))


async def update(services: AdministratorServices, principal: AdministratorPrincipal, request: UpdateNamespace) -> SharedNamespaceView:
    _require_verified_changes(request.namespace)
    return _namespace_written(await services.changes.update_namespace(principal, request.namespace_id, request.namespace))


_RECOVERY = "The namespace change may have committed. Call admin_discover with request.operation list_namespaces and check the namespace and revisions before retrying."
OPERATIONS = (
    change(create, "Supply the namespace name and optional access_changes using identities from read_group_grants.", interaction=Interaction.REVERSIBLE, recovery=_RECOVERY),
    change(update, "Send expected_revision and optional access_changes; unlisted grants are preserved. To change a namespace description, also send "
           "expected_root_revision; omit both description fields to preserve it, or send an empty description to clear it.",
           interaction=Interaction.REVERSIBLE, recovery=_RECOVERY),
)
