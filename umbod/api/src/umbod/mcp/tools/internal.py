from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import AuthorizationError, ToolError
from fastmcp.server.auth import AuthContext, run_auth_checks
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import AuthMiddleware, CallNext, MiddlewareContext
from fastmcp.server.providers import LocalProvider
from fastmcp.server.transforms.visibility import apply_session_transforms, is_enabled
from fastmcp.tools import Tool, ToolResult
from mcp.types import ListToolsRequest

from umbod.mcp.agent_behaviour.reservations import DIAGNOSTIC_TOOL_NAME
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.connectors.native.tools.discovery.search import ConnectorToolSearchCandidate
from umbod.mcp.filesystem import FILESYSTEM_TOOL_NAMES, FilesystemVisibilityMiddleware
from umbod.mcp.tools.registration import ObservedFunctionTool


_FILESYSTEM = "internal:filesystem"
_AGENT_BEHAVIOUR = "internal:agent-behaviour"


def internal_provider_key(name: str) -> str:
    if name in FILESYSTEM_TOOL_NAMES:
        return _FILESYSTEM
    if name == DIAGNOSTIC_TOOL_NAME:
        return _AGENT_BEHAVIOUR
    return ""


async def _authorized(tool: Tool) -> bool:
    if not is_enabled(tool) or tool.auth is None:
        return False
    try:
        return await run_auth_checks(tool.auth, AuthContext(token=get_access_token(), component=tool))
    except AuthorizationError:
        return False


class InternalToolProvider:
    def __init__(self, server: FastMCP, filesystem: LocalProvider, enabled: Callable[[str], bool]) -> None:
        self._server = server
        self._sources = {_FILESYSTEM: filesystem, _AGENT_BEHAVIOUR: server.local_provider}
        self._enabled = enabled

    async def configured_tool_name_claims(self) -> tuple[str, ...]:
        return tuple(sorted(tool.name for tool in await self._registered_tools()))

    async def _registered_tools(self) -> list[ObservedFunctionTool]:
        return [
            tool for key, source in self._sources.items() if self._enabled(key) for tool in await source.list_tools()
            if isinstance(tool, ObservedFunctionTool) and internal_provider_key(tool.name) == key
        ]

    async def _visible(self, tools: Sequence[ObservedFunctionTool]) -> Sequence[Tool]:
        from umbod.mcp.agent_behaviour.visibility import DiagnosticVisibilityMiddleware
        from umbod.mcp.tools.exposure import DirectToolExposure

        if not tools or current_request_connector_scope():
            return ()

        async def authorized(context: MiddlewareContext[ListToolsRequest]) -> Sequence[Tool]:
            del context
            visible: Sequence[Tool] = tools
            for transform in self._server.transforms:
                if not isinstance(transform, DirectToolExposure):
                    visible = await transform.list_tools(visible)
            originals = {id(tool) for tool in tools}
            return [
                tool for tool in await apply_session_transforms(visible)
                if id(tool) in originals and await _authorized(tool)
            ]

        keys = {internal_provider_key(tool.name) for tool in tools}
        discover: CallNext[ListToolsRequest, Sequence[Tool]] = authorized
        for layer in reversed(self._server.middleware):
            if (
                isinstance(layer, AuthMiddleware)
                or (_FILESYSTEM in keys and isinstance(layer, FilesystemVisibilityMiddleware))
                or (_AGENT_BEHAVIOUR in keys and isinstance(layer, DiagnosticVisibilityMiddleware))
            ):
                discover = partial(layer.on_list_tools, call_next=discover)
        return await discover(MiddlewareContext(message=ListToolsRequest(method="tools/list"), method="tools/list"))

    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]:
        return [
            ConnectorToolSearchCandidate(
                tool_name=tool.name, operation_name=tool.name, connector_id=internal_provider_key(tool.name),
                description=tool.description or "", input_schema=tool.parameters,
            )
            for tool in await self._visible(await self._registered_tools())
        ]

    async def _resolve(self, name: str) -> Sequence[Tool]:
        key = internal_provider_key(name)
        source = self._sources.get(key)
        if source is None or not self._enabled(key):
            return ()
        tool = await source.get_tool(name)
        if not isinstance(tool, ObservedFunctionTool) or tool.name != name:
            return ()
        return await self._visible([tool])

    async def owns_tool(self, tool_name: str) -> bool:
        return bool(await self._resolve(tool_name))

    async def execute_tool(self, tool_name: str, arguments: Mapping[str, Any]) -> ToolResult:
        tools = await self._resolve(tool_name)
        if len(tools) != 1:
            raise ToolError("Tool is not available")
        return await tools[0].run(dict(arguments))
