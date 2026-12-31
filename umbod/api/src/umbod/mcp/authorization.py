from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

from fastmcp import FastMCP
from fastmcp.server.auth import AuthContext
from fastmcp.tools import Tool

from umbod.core.callers import LegacyGroupClaimPolicy
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.permissions import (
    ConnectorCapabilityPermission,
    ConnectorCapabilityRef,
    InMemoryGroupConnectorToolPermissions,
)
from umbod.mcp.skills import PublishedSkillCatalogProvider
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth
from umbod.mcp.auth.membership import (
    McpAccessTokenAvailability, capture_mcp_caller, discovery_capabilities, restricted_mcp_grants, verified_grant_context,
)
from umbod.mcp.tools.registration import ObservedFunctionTool
from umbod.mcp.connectors.sdk.provider import ManagedSdkTool
from umbod.mcp.connectors.sdk.reads import ManagedReadComponent
from umbod.mcp.connectors.sdk.uploads import ManagedUploadResource, ManagedUploadTool


class SharedDownstreamCapabilityComponent:
    def group_permission_ref(self, context: AuthContext) -> ConnectorCapabilityRef | None:
        return _capability_ref_from_context(context)


class _ManagedPlatformToolCheck:
    def __init__(self, server: FastMCP, tool: ObservedFunctionTool) -> None:
        self._server = server
        self._tool = tool
        self._name = tool.name

    def __call__(self, context: AuthContext) -> bool:
        grants = restricted_mcp_grants(self._server, context.token or McpAccessTokenAvailability.UNAVAILABLE)
        return grants is None or (
            context.token is not None and verified_grant_context(self._server, context.token) is not None
            and self.registered(self._server, context.component)
        )

    def registered(self, server: FastMCP, component: object) -> bool:
        return server is self._server and component is self._tool and self._tool.name == self._name

    def bind_descriptor(self, original: Tool, descriptor: ObservedFunctionTool) -> None:
        if self.registered(self._server, original):
            bind_platform_tool(self._server, descriptor)


def bind_platform_tool(server: FastMCP, tool: ObservedFunctionTool) -> None:
    if isinstance(server.auth, PublicManagedMultiAuth):
        tool.auth = _ManagedPlatformToolCheck(server, tool)


def platform_tool_descriptor(tool: Tool, *, description: str, tags: set[str]) -> Tool:
    descriptor = tool.model_copy(update={"description": description, "tags": tags})
    auth = tool.auth
    if type(auth) is _ManagedPlatformToolCheck and type(descriptor) is ObservedFunctionTool:
        auth.bind_descriptor(tool, descriptor)
    return descriptor


def managed_capability_permission_check(
    server: FastMCP, legacy: Callable[[AuthContext], Awaitable[bool]], skills: PublishedSkillCatalogProvider,
    filesystem_admits: Callable[[FastMCP, AuthContext], Awaitable[bool]],
) -> Callable[[AuthContext], Awaitable[bool]]:
    async def check(context: AuthContext) -> bool:
        if isinstance(context.component, (ManagedSdkTool, ManagedReadComponent, ManagedUploadResource, ManagedUploadTool)):
            return context.component.is_visible()
        grants = restricted_mcp_grants(server, context.token or McpAccessTokenAvailability.UNAVAILABLE)
        if grants is None:
            if isinstance(context.component, SharedDownstreamCapabilityComponent) and context.token is not None:
                capabilities = discovery_capabilities(server, context.token)
                if capabilities is not None:
                    return context.component.group_permission_ref(context) in capabilities
            return await legacy(context)
        if context.token is None or verified_grant_context(server, context.token) is None:
            return False
        if await skills.admits(context.token, context.component) or await filesystem_admits(server, context):
            return True
        component_auth = getattr(context.component, "auth", None)
        if type(component_auth) is _ManagedPlatformToolCheck:
            return component_auth.registered(server, context.component)
        if isinstance(context.component, SharedDownstreamCapabilityComponent):
            ref = context.component.group_permission_ref(context)
            return ref is not None and ref in grants.capabilities
        return False

    return check


def connector_capability_permission_check(
    permissions: InMemoryGroupConnectorToolPermissions,
    server: FastMCP,
) -> Callable[[AuthContext], bool]:
    def check(context: AuthContext) -> bool:
        ref = _capability_ref_from_context(context)
        if ref is None:
            return True
        access_token = context.token
        if access_token is None:
            return False
        caller = capture_mcp_caller(
            server, access_token, permissions.group_claim_fields, LegacyGroupClaimPolicy.RUNTIME,
        )
        return ConnectorCapabilityPermission(
            connector_id=ref.connector_id,
            capability_kind=ref.capability_kind,
            capability_key=ref.capability_key,
        ) in permissions.allowed_capabilities(caller.groups)

    return check


def _capability_ref_from_context(context: AuthContext) -> ConnectorCapabilityRef | None:
    tool = context.tool
    if tool is not None:
        metadata = tool.get_meta()
        connector_id = metadata.get("connector_id") if isinstance(metadata, Mapping) else None
        operation_name = metadata.get("operation_name") if isinstance(metadata, Mapping) else None
        if isinstance(connector_id, str) and isinstance(operation_name, str):
            return ConnectorCapabilityRef(
                connector_id=connector_id,
                capability_kind="tool",
                capability_key=operation_name,
            )
        return None

    component = getattr(context, "component", None)
    if component is None:
        return None
    metadata = _component_meta(component)
    connector_id = metadata.get("connector_id")
    capability_kind = metadata.get("capability_kind")
    capability_key = metadata.get("capability_key") or metadata.get("operation_name")
    if (
        isinstance(connector_id, str)
        and isinstance(capability_kind, str)
        and isinstance(capability_key, str)
        and capability_kind in {"tool", "prompt", "resource", "resource_template"}
    ):
        return ConnectorCapabilityRef(
            connector_id=connector_id,
            capability_kind=cast(CapabilityKind, capability_kind),
            capability_key=capability_key,
        )
    return None


def _component_meta(component: Any) -> Mapping[str, object]:
    get_meta = getattr(component, "get_meta", None)
    if callable(get_meta):
        metadata = get_meta()
        if isinstance(metadata, Mapping):
            return metadata
    metadata = getattr(component, "meta", None)
    if isinstance(metadata, Mapping):
        return metadata
    return {}
