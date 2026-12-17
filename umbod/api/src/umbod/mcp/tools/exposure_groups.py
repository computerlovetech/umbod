from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token

from umbod.core.callers import GroupMembership, LegacyGroupClaimPolicy
from umbod.core.identity.portable import managed_id_from_permission_id, portable_permission_id
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions import ConnectorToolPermission, InMemoryGroupConnectorToolPermissions
from umbod.core.tool_exposure import CONFIGURABLE_INTERNAL_KEYS
from umbod.mcp.auth.membership import capture_mcp_caller, restricted_mcp_grants


def granting_groups(server: FastMCP, provider_key: str, operation: str) -> frozenset[str]:
    permissions: InMemoryGroupConnectorToolPermissions | None = getattr(
        server, "group_connector_tool_permissions", None
    )
    token = get_access_token()
    if token is None:
        return frozenset()
    if provider_key in CONFIGURABLE_INTERNAL_KEYS:
        fields = permissions.group_claim_fields if permissions is not None else (server.permission_group_claim,)
        caller = capture_mcp_caller(server, token, fields, LegacyGroupClaimPolicy.RUNTIME)
        return frozenset(caller.groups.group_ids)
    if permissions is None:
        return frozenset()
    restricted = restricted_mcp_grants(server, token)

    kind, _, connector_id = provider_key.partition(":")
    if kind == "portable":
        try:
            connector_id = portable_permission_id(managed_id_from_permission_id(provider_key))
        except ValueError:
            return frozenset()
    elif kind != "connector" or not connector_id:
        return frozenset()

    if restricted is not None:
        exact = ConnectorCapabilityRef(connector_id, "tool", operation)
        if exact in restricted.capabilities or (kind == "portable" and connector_id in restricted.connector_ids):
            return frozenset({restricted.group_id})
        return frozenset()
    caller = capture_mcp_caller(server, token, permissions.group_claim_fields, LegacyGroupClaimPolicy.RUNTIME)
    tool = ConnectorToolPermission(connector_id, operation)
    granting: set[str] = set()
    for group_id in caller.groups.group_ids:
        membership = GroupMembership(group_ids=(group_id,))
        if tool in permissions.allowed_tools(membership) or (
            kind == "portable" and connector_id in permissions.explicitly_granted_connector_ids(membership)
        ):
            granting.add(group_id)
    return frozenset(granting)
