from fastmcp import FastMCP

from umbod.core.tool_exposure import ExposureMode, ProviderExposureMap
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools.exposure import DirectToolExposure, ProviderRouting
from umbod.mcp.tools.registry import McpToolRegistry

from .codemode import register_connector_code_mode_tool
from .deferred import register_connector_execute_tool
from .discovery import register_connector_search_tool
from .runtime import ToolExposureRuntime
from .sandbox import FastMcpMontyCodeModeAdapter
from .search import InMemoryFuzzyConnectorToolSearch


def install_tool_exposure(
    server: FastMCP, publisher: McpInvocationPublisher, policies: ProviderExposureMap, *,
    direct_only: frozenset[str], tool_identities: dict[str, tuple[str, str]], timeout_seconds: float,
    connector_mode: ExposureMode,
) -> ToolExposureRuntime:
    routing = ProviderRouting(server, policies, connector_mode=connector_mode, direct_only=direct_only)
    runtime = ToolExposureRuntime(
        routing, InMemoryFuzzyConnectorToolSearch(), FastMcpMontyCodeModeAdapter(timeout_seconds),
    )
    server.tool_exposure_runtime = runtime
    server.add_transform(DirectToolExposure(routing, tool_identities))
    tools = McpToolRegistry(server)
    provider, registrar = tools.new_observed_provider(publisher)
    register_connector_search_tool(server, registrar, provider, routing)
    register_connector_execute_tool(server, registrar)
    register_connector_code_mode_tool(server, registrar)
    tools.mount(provider)
    return runtime
