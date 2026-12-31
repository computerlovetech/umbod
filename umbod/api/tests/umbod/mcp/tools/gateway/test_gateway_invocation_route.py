import asyncio
from collections.abc import Mapping
from typing import Any, Literal

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult

from umbod.core.tool_exposure import ProviderExposure
from umbod.mcp.connectors.invocation_route import invocation_route
from umbod.mcp.tools.exposure import ProviderRouting
from umbod.mcp.tools.gateway.authorization import UnrestrictedConnectorTools
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime
from umbod.mcp.tools.gateway.sandbox import FastMcpMontyCodeModeAdapter
from umbod.mcp.tools.gateway.search import ConnectorToolSearchCandidate, InMemoryFuzzyConnectorToolSearch


class DispatchProbe:
    def __init__(self) -> None:
        self.barrier = asyncio.Barrier(2)
        self.calls: dict[str, str] = {}

    async def configured_tool_name_claims(self) -> tuple[str, ...]:
        return "forecast", "temperature"

    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]:
        return [
            ConnectorToolSearchCandidate(
                tool_name=name, connector_id=name, operation_name="read", description=name, input_schema={},
            )
            for name in await self.configured_tool_name_claims()
        ]

    async def owns_tool(self, tool_name: str) -> bool:
        return tool_name in await self.configured_tool_name_claims()

    async def execute_tool(self, tool_name: str, arguments: Mapping[str, Any]) -> ToolResult:
        await self.barrier.wait()
        self.calls[tool_name] = invocation_route.get()
        raise ToolError("Dispatch failed")


@pytest.mark.asyncio
async def test_gateway_route_is_isolated_and_reset_after_failed_dispatch() -> None:
    routing = ProviderRouting(FastMCP("gateway"), {
        "connector:forecast": ProviderExposure(mode="deferred"),
        "connector:temperature": ProviderExposure(mode="code_mode"),
    }, connector_mode="direct")
    runtime = ToolExposureRuntime(routing, InMemoryFuzzyConnectorToolSearch(), FastMcpMontyCodeModeAdapter(1))
    probe = DispatchProbe()
    runtime.add_gateway_provider(probe)

    async def dispatch(name: str, route: Literal["execute_tool", "execute_code"]) -> None:
        with pytest.raises(ToolError, match="Dispatch failed"):
            await runtime.execute_gateway_tool(name, {"route": "direct"}, UnrestrictedConnectorTools(), route=route)
        assert invocation_route.get() == "direct"

    async with asyncio.timeout(5):
        await asyncio.gather(dispatch("forecast", "execute_tool"), dispatch("temperature", "execute_code"))
    assert probe.calls == {"forecast": "deferred", "temperature": "code_mode"}
