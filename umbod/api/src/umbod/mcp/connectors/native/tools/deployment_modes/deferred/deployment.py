from collections.abc import Callable

from fastmcp import FastMCP

from umbod.mcp.tools.registration import McpObservedToolRegistrar

from umbod.core.connectors.native.runtime.tools import ConnectorToolMapping
from umbod.mcp.connectors.native.tools.infrastructure.client_notifications import (
    ToolListChangedClientNotifier,
)
from umbod.mcp.connectors.native.tools.runtime.ports import ConnectorToolExposureStrategy
from umbod.mcp.connectors.native.tools.deployment_modes.deferred.exposure import (
    DeferredConnectorToolExposureStrategy,
)
from umbod.mcp.connectors.native.tools.deployment_modes.deferred.tools import (
    DEFERRED_SEARCH_DESCRIPTION,
    register_connector_execute_tool,
)
from umbod.mcp.connectors.native.tools.discovery.tools import register_connector_search_tool
from umbod.mcp.connectors.native.tools.invocation.ports import ConnectorToolInvoker
from umbod.mcp.connectors.native.tools.runtime.registry import RuntimeConnectorToolRegistry
from umbod.mcp.connectors.native.tools.discovery.search import InMemoryFuzzyConnectorToolSearch


class DeferredConnectorToolDeploymentFactory:
    def create_exposure_strategy(
        self,
        mcp: FastMCP,
        invoker_factory: Callable[[ConnectorToolMapping], ConnectorToolInvoker],
        client_notifier: ToolListChangedClientNotifier,
    ) -> ConnectorToolExposureStrategy:
        del mcp, invoker_factory
        return DeferredConnectorToolExposureStrategy(client_notifier)

    def register_fixed_tools(
        self,
        mcp: FastMCP,
        registry: RuntimeConnectorToolRegistry,
        registrar: McpObservedToolRegistrar,
    ) -> None:
        del registry
        setattr(mcp, "connector_tool_search", InMemoryFuzzyConnectorToolSearch())
        register_connector_search_tool(mcp, DEFERRED_SEARCH_DESCRIPTION, registrar, tag="deferred")
        register_connector_execute_tool(mcp, registrar)
