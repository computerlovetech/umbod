from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token

from umbod.core.permissions.authority import ConnectorGrantSnapshot
from umbod.core.callers import GroupMembership, LegacyGroupClaimPolicy
from umbod.core.identity.sdk import managed_id_from_permission_id, sdk_permission_id
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions import ConnectorToolPermission, InMemoryGroupConnectorToolPermissions
from umbod.core.tool_exposure import CONFIGURABLE_INTERNAL_KEYS, BuiltinProvider
from umbod.mcp.auth.membership import capture_mcp_caller, connector_mcp_grants, verified_grant_context


def granting_groups(server: FastMCP, provider_key: str, operation: str) -> frozenset[str]:
    permissions: InMemoryGroupConnectorToolPermissions | None = getattr(
        server, "group_connector_tool_permissions", None
    )
    token = get_access_token()
    if token is None:
        return frozenset()
    if provider_key in CONFIGURABLE_INTERNAL_KEYS:
        managed = verified_grant_context(server, token)
        if managed is not None:
            if provider_key != BuiltinProvider.FILESYSTEM.value.key:
                return frozenset()
            return frozenset(group.group_id for group in managed.sources.groups)
        fields = permissions.group_claim_fields if permissions is not None else (server.permission_group_claim,)
        caller = capture_mcp_caller(server, token, fields, LegacyGroupClaimPolicy.RUNTIME)
        return frozenset(caller.groups.group_ids)
    restricted = connector_mcp_grants(server, token)

    kind, _, connector_id = provider_key.partition(":")
    if kind == "sdk":
        try:
            connector_id = sdk_permission_id(managed_id_from_permission_id(provider_key))
        except ValueError:
            return frozenset()
    elif kind != "connector" or not connector_id:
        return frozenset()

    if isinstance(restricted, ConnectorGrantSnapshot):
        return restricted.granting_groups(ConnectorCapabilityRef(connector_id, "tool", operation))
    if restricted is not None or permissions is None:
        return frozenset()
    caller = capture_mcp_caller(server, token, permissions.group_claim_fields, LegacyGroupClaimPolicy.RUNTIME)
    tool = ConnectorToolPermission(connector_id, operation)
    granting: set[str] = set()
    for group_id in caller.groups.group_ids:
        membership = GroupMembership(group_ids=(group_id,))
        if tool in permissions.allowed_tools(membership):
            granting.add(group_id)
    return frozenset(granting)
