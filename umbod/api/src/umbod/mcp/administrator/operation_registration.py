from collections.abc import Callable

from fastmcp.utilities.authorization import AuthContext

from umbod.mcp.tools import McpObservedToolRegistrar

from .authorization import administrator_authorization_check
from .operation_facade import (
    AdministratorOperationFacade,
    AdministratorOperationFacadeWithoutNamespaces,
)

_DISCOVER_OPERATIONS = "list_connectors, list_groups, list_permission_targets, "
_DISCOVER_USERS = (
    "Search users by a nonblank "
    "name or email query; only users observed by Umbod are included. Use exact IDs from results."
)
_DISCOVER = (
    "Discover administration targets. Set request.operation to " + _DISCOVER_OPERATIONS
    + "search_users, or list_namespaces. " + _DISCOVER_USERS
    + " List namespaces returns shared namespace policies and current revisions."
)
_DISCOVER_WITHOUT_NAMESPACES = (
    "Discover administration targets. Set request.operation to " + _DISCOVER_OPERATIONS
    + "or search_users. " + _DISCOVER_USERS
)
_APPLY_PATCHES = (
    "Connector and group changes "
    "are patches; omitted targets stay unchanged. Connector activation and policy changes may "
    "target the same tool, but do not repeat targets within an operation type, send multiple "
    "description operations, or repeat group IDs or capability targets within a group. Empty "
    "connector operations only read; a group patch needs at least one change. Enabled adds a "
    "grant; disabled removes it (not a deny). Read connector revisions before changing "
    "invocation policies (tools only) or descriptions. "
)
_APPLY_UNCERTAIN = "If the outcome is uncertain, inspect current state before retrying."
_APPLY = (
    "Apply one administration change. Set request.operation to update_connector_configuration, "
    "update_group_permissions, create_namespace, or update_namespace. " + _APPLY_PATCHES
    + "Namespace updates "
    "replace the full group list and require expected_revision. To change a namespace description, "
    "also send expected_root_revision; omit both description fields to preserve it, or send an empty "
    "description to clear it. " + _APPLY_UNCERTAIN
)
_APPLY_WITHOUT_NAMESPACES = (
    "Apply one administration change. Set request.operation to update_connector_configuration "
    "or update_group_permissions. " + _APPLY_PATCHES + _APPLY_UNCERTAIN
)


def register_administrator_operation_tools(
    registrar: McpObservedToolRegistrar,
    facade: AdministratorOperationFacade,
    membership_claim: str,
    required_membership: str,
) -> None:
    authorization = administrator_authorization_check(membership_claim, required_membership)
    registrar.register(
        facade.admin_discover,
        name="admin_discover",
        description=_DISCOVER,
        auth=authorization,
        builtin_response=True,
    )
    _register_inspect(registrar, facade, authorization)
    registrar.register(
        facade.admin_apply,
        name="admin_apply",
        description=_APPLY,
        auth=authorization,
        builtin_response=True,
    )


def _register_inspect(
    registrar: McpObservedToolRegistrar,
    facade: AdministratorOperationFacade | AdministratorOperationFacadeWithoutNamespaces,
    authorization: Callable[[AuthContext], bool],
) -> None:
    registrar.register(
        facade.admin_inspect,
        name="admin_inspect",
        description=(
            "Inspect one administration target. Set request.operation to read_connector_configuration "
            "with a connector kind and ID, or read_group_permissions with an exact group ID. "
            "Connector configuration includes capability keys and revisions. Group permissions are "
            "direct stored grants, including stale grants, not effective access."
        ),
        auth=authorization,
        builtin_response=True,
    )


def register_administrator_operation_tools_without_namespaces(
    registrar: McpObservedToolRegistrar,
    facade: AdministratorOperationFacade,
    membership_claim: str,
    required_membership: str,
) -> None:
    authorization = administrator_authorization_check(membership_claim, required_membership)
    operations = AdministratorOperationFacadeWithoutNamespaces(facade)
    registrar.register(
        operations.admin_discover,
        name="admin_discover",
        description=_DISCOVER_WITHOUT_NAMESPACES,
        auth=authorization,
        builtin_response=True,
    )
    _register_inspect(registrar, operations, authorization)
    registrar.register(
        operations.admin_apply,
        name="admin_apply",
        description=_APPLY_WITHOUT_NAMESPACES,
        auth=authorization,
        builtin_response=True,
    )
