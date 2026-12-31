from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import AuthorizationError, ToolError
from fastmcp.server.auth import AuthContext, run_auth_checks
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import AuthMiddleware, CallNext, Middleware, MiddlewareContext
from fastmcp.server.providers import LocalProvider
from fastmcp.server.transforms.visibility import apply_session_transforms, is_enabled
from fastmcp.tools import Tool, ToolResult
from mcp.types import ListToolsRequest

from umbod.core.tool_exposure import BuiltinProvider
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.tools.gateway.search import ConnectorToolSearchCandidate
from umbod.mcp.tools.exposure import DirectToolExposure
from umbod.mcp.tools.registration import ObservedFunctionTool


async def _authorized(tool: Tool) -> bool:
    if not is_enabled(tool) or tool.auth is None:
        return False
    try:
        return await run_auth_checks(tool.auth, AuthContext(token=get_access_token(), component=tool))
    except AuthorizationError:
        return False


class InternalToolProvider:
    def __init__(
        self, server: FastMCP, source: LocalProvider, enabled: Callable[[str], bool], *,
        owner: BuiltinProvider, visibility: type[Middleware],
    ) -> None:
        self._server = server
        self._source = source
        self._owner = owner
        self._visibility = visibility
        self._enabled = enabled

    @property
    def owner(self) -> BuiltinProvider:
        return self._owner

    async def configured_tool_name_claims(self) -> tuple[str, ...]:
        return tuple(sorted(tool.name for tool in await self._registered_tools()))

    async def _registered_tools(self) -> list[ObservedFunctionTool]:
        if not self._enabled(self._owner.value.key):
            return []
        return [
            tool for tool in await self._source.list_tools()
            if isinstance(tool, ObservedFunctionTool) and tool.owner is self._owner
        ]

    async def _visible(self, tools: Sequence[ObservedFunctionTool]) -> Sequence[Tool]:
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

        discover: CallNext[ListToolsRequest, Sequence[Tool]] = authorized
        for layer in reversed(self._server.middleware):
            if isinstance(layer, (AuthMiddleware, self._visibility)):
                discover = partial(layer.on_list_tools, call_next=discover)
        return await discover(MiddlewareContext(message=ListToolsRequest(method="tools/list"), method="tools/list"))

    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]:
        return [
            ConnectorToolSearchCandidate(
                tool_name=tool.name, operation_name=tool.name, connector_id=self._owner.value.key,
                description=tool.description or "", input_schema=tool.parameters,
            )
            for tool in await self._visible(await self._registered_tools())
        ]

    async def _resolve(self, name: str) -> Sequence[Tool]:
        if not self._enabled(self._owner.value.key):
            return ()
        tool = await self._source.get_tool(name)
        if isinstance(tool, ObservedFunctionTool) and tool.owner is self._owner and tool.name == name:
            return await self._visible([tool])
        return ()

    async def owns_tool(self, tool_name: str) -> bool:
        return bool(await self._resolve(tool_name))

    async def execute_tool(self, tool_name: str, arguments: Mapping[str, Any]) -> ToolResult:
        tools = await self._resolve(tool_name)
        if len(tools) != 1:
            raise ToolError("Tool is not available")
        return await tools[0].run(dict(arguments))
