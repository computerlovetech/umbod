from collections.abc import Sequence

from fastmcp import FastMCP

from umbod.core.connectors.native.runtime.tools import ConnectorToolMapping
from umbod.core.tool_exposure import ProviderExposureMap
from umbod.mcp.connectors.native.tools import register_connector_tools
from umbod.mcp.public_tools import install_public_tool_exposure
from umbod.mcp.signals import McpInvocationPublisher, McpSignals


async def register_public_connector_tools(
    server: FastMCP, *, signals: McpSignals, provider_exposure: ProviderExposureMap,
    connector_tool_mappings: Sequence[ConnectorToolMapping], connector_code_execution_timeout_seconds: float,
    **options: object,
) -> None:
    exposure = install_public_tool_exposure(
        server, McpInvocationPublisher(signals), provider_exposure,
        connector_tool_mappings, connector_code_execution_timeout_seconds, connector_mode="direct",
    )
    await register_connector_tools(
        server, exposure, signals=signals, connector_tool_mappings=connector_tool_mappings, **options,
    )
