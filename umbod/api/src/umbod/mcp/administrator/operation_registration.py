from umbod.mcp.tools import McpObservedToolRegistrar

from .authorization import administrator_authorization_check
from .operation_facade import AdministratorOperationFacade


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
        description=(
            "Discover administration targets. Set request.operation to list_connectors, list_groups, "
            "list_permission_targets, search_users, or list_namespaces. Permission targets include "
            "tool descriptions and advisory read-only hints when available. Skip tools whose read-only "
            "behavior is unclear when granting read-only access. Search users by a nonblank "
            "name or email query; only users observed by Umbod are included. Use exact IDs from results. "
            "List namespaces returns shared namespace policies and current revisions."
        ),
        auth=authorization,
        builtin_response=True,
    )
    registrar.register(
        facade.admin_inspect,
        name="admin_inspect",
        description=(
            "Inspect one administration target. Set request.operation to read_connector_configuration "
            "with a connector kind and ID, or read_group_permissions with an exact group ID. "
            "Connector configuration includes capability keys and revisions. Omit resource_kind for "
            "the connector and capability response, or pass 'all' or one resource kind for typed "
            "assignments. These are stored grants, not effective access."
        ),
        auth=authorization,
        builtin_response=True,
    )
    registrar.register(
        facade.admin_apply,
        name="admin_apply",
        description=(
            "Apply one administration change. Set request.operation to update_connector_configuration, "
            "update_group_permissions, create_group, update_group, delete_group, create_namespace, or "
            "update_namespace. Creating a group grants no permissions and changes no provider mappings. "
            "Use the exact ID and current revision from list_groups for metadata updates and deletion. "
            "Deletion always requires explicit human confirmation through MCP elicitation; if the client "
            "cannot prompt, use the admin UI. Connector configuration and group permission changes "
            "are patches; omitted targets stay unchanged. Connector activation and policy changes may "
            "target the same tool, but do not repeat targets within an operation type, send multiple "
            "description operations, or repeat group IDs or capability targets within a group. Empty "
            "connector operations only read; a group patch needs at least one change. Enabled adds a "
            "grant; disabled removes it (not a deny). Read connector revisions before changing "
            "invocation policies (tools only) or descriptions. Namespace updates "
            "replace the full group list and require expected_revision. To change a namespace description, "
            "also send expected_root_revision; omit both description fields to preserve it, or send an empty "
            "description to clear it. If the outcome is uncertain, inspect current state before retrying."
        ),
        auth=authorization,
        builtin_response=True,
    )
