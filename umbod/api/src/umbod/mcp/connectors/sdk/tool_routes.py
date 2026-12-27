from collections.abc import Sequence
from typing import Unpack

from fastmcp import FastMCP
from fastmcp.server.transforms import GetToolNext, Transform
from fastmcp.tools import Tool
from umbod.mcp.tools.exposure import ToolLookup

from .code_names import managed_tool_name
from .route_owners import ManagedRouteOwner, external_route_providers


class _ExternalToolRoutes(Transform):
    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return tuple(tool for tool in tools if not managed_tool_name(tool.name))

    async def get_tool(
        self, name: str, call_next: GetToolNext, **options: Unpack[ToolLookup],
    ) -> Tool | None:
        if managed_tool_name(name):
            return None
        tool = await call_next(name, **options)
        return tool if tool is not None and not managed_tool_name(tool.name) else None


def reserve_managed_tools(server: FastMCP, managed: ManagedRouteOwner) -> None:
    for provider in external_route_providers(server, managed):
        provider.add_transform(_ExternalToolRoutes())
