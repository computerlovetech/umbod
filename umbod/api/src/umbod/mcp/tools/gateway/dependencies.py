from fastmcp.server.dependencies import get_access_token, get_server

from umbod.core.callers import LegacyGroupClaimPolicy
from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp.auth.membership import McpAccessTokenAvailability, capture_mcp_caller, discovery_capabilities, verified_mcp_caller
from umbod.mcp.tools.gateway.authorization import (
    ManagedConnectorTools,
    ConnectorToolAuthorizationScope,
    RestrictedConnectorTools,
    UnrestrictedConnectorTools,
)
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime


def get_tool_exposure_runtime() -> ToolExposureRuntime:
    return get_server().tool_exposure_runtime


def get_allowed_connector_tool_refs() -> ConnectorToolAuthorizationScope:
    server = get_server()
    access_token = get_access_token()
    grants = discovery_capabilities(server, access_token or McpAccessTokenAvailability.UNAVAILABLE)
    if grants is not None:
        human = access_token is not None and verified_mcp_caller(server, access_token) is not None
        scope = RestrictedConnectorTools if human else ManagedConnectorTools
        return scope(frozenset(
            ConnectorToolRef(ref.connector_id, ref.capability_key) for ref in grants if ref.capability_kind == "tool"
        ))
    permissions: InMemoryGroupConnectorToolPermissions | None = getattr(
        server, "group_connector_tool_permissions", None
    )
    if permissions is None:
        return UnrestrictedConnectorTools()
    caller = capture_mcp_caller(
        server, access_token or McpAccessTokenAvailability.UNAVAILABLE, permissions.group_claim_fields, LegacyGroupClaimPolicy.RUNTIME,
    )
    return RestrictedConnectorTools(
        frozenset(
            ConnectorToolRef(permission.connector_id, permission.operation_name)
            for permission in permissions.allowed_tools(caller.groups)
        )
    )
