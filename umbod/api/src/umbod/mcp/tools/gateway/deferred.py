from typing import Annotated, Any

from umbod.mcp.tools.registration import McpObservedToolRegistrar
from fastmcp import FastMCP
from fastmcp.dependencies import Depends
from fastmcp.tools import ToolResult
from pydantic import Field

from umbod.mcp.authorization import bind_platform_tool
from umbod.mcp.tools.gateway.authorization import (
    ConnectorToolAuthorizationScope,
)
from umbod.mcp.tools.gateway.dependencies import (
    get_allowed_connector_tool_refs,
    get_tool_exposure_runtime,
)
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime

ExecuteToolName = Annotated[
    str, Field(description="Generated name of the connector tool to execute.")
]
ExecuteArguments = Annotated[
    dict[str, Any], Field(description="Arguments passed to the connector tool.")
]
DEFERRED_SEARCH_DESCRIPTION = (
    "Search connector tools currently accessible to the authenticated user."
)


async def execute_tool(
    tool_name: ExecuteToolName,
    arguments: ExecuteArguments,
    registry: ToolExposureRuntime = Depends(get_tool_exposure_runtime),
    allowed_tool_refs: ConnectorToolAuthorizationScope = Depends(get_allowed_connector_tool_refs),
) -> ToolResult:
    return await registry.execute_tool(tool_name, arguments, allowed_tool_refs)


def register_connector_execute_tool(mcp: FastMCP, registrar: McpObservedToolRegistrar) -> None:
    tool = registrar.register(
        execute_tool,
        auth=None,
        name="execute_tool",
        description="Execute an accessible connector tool by its generated name.",
        tags={"connectors", "deferred"},
        meta={"version": "1.0.0"},
    )
    bind_platform_tool(mcp, tool)
