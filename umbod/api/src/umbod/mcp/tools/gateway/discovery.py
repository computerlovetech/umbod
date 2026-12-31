from typing import Annotated, Unpack

from umbod.mcp.tools.exposure import ProviderRouting, ToolLookup
from umbod.mcp.tools.gateway.codemode import CODEMODE_SEARCH_DESCRIPTION
from umbod.mcp.tools.gateway.deferred import DEFERRED_SEARCH_DESCRIPTION

from umbod.mcp.tools.registration import McpObservedToolRegistrar

from collections.abc import Sequence

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.providers import LocalProvider
from fastmcp.server.transforms import GetToolNext, Transform
from fastmcp.tools import Tool
from pydantic import Field

from umbod.mcp.tools.gateway.manifest import (
    ConnectorCapabilityManifest,
    ConnectorCapabilityManifestFormatter,
    ConnectorCapabilityManifestService,
)
from umbod.mcp.authorization import bind_platform_tool, platform_tool_descriptor
from umbod.mcp.tools.gateway.search import (
    ConnectorToolSearchCandidate,
    ConnectorToolSearchInput,
    ConnectorToolSearchOutput,
)
from umbod.mcp.tools.gateway.dependencies import (
    get_allowed_connector_tool_refs,
    get_tool_exposure_runtime,
)

SearchQuery = Annotated[str, Field(description="Text used to find accessible connector tools.")]
SearchLimit = Annotated[
    int, Field(default=10, description="Maximum number of connector tools to return.")
]
ConnectorIds = Annotated[
    tuple[str, ...],
    Field(
        default=(),
        description=(
            "Optional connector IDs from the capability manifest used to narrow search results."
        ),
    ),
]
_SCOPE_DESCRIPTION = (
    " Use connector_ids to narrow results to connector IDs represented by the capability manifest."
)


async def search_tools(
    query: SearchQuery,
    limit: SearchLimit,
    connector_ids: ConnectorIds,
) -> ConnectorToolSearchOutput:
    registry = get_tool_exposure_runtime()
    allowed_tool_refs = get_allowed_connector_tool_refs()
    candidates = await registry.gateway_candidates(allowed_tool_refs, route="search")
    return registry.search.search(
        ConnectorToolSearchInput(
            query=query,
            limit=limit,
            connector_ids=connector_ids,
            candidates=candidates,
        )
    )


_GATEWAY_TOOLS = frozenset({"search_tools", "execute_tool", "execute_code"})


def _available_gateways(candidates: Sequence[ConnectorToolSearchCandidate]) -> set[str]:
    executors = {name for candidate in candidates for name in candidate.executors}
    return executors | {"search_tools"} if executors else set()


class ConnectorSearchManifestTransform(Transform):
    def __init__(self, routing: ProviderRouting, character_budget: int) -> None:
        self._routing = routing
        self._manifest_service = ConnectorCapabilityManifestService()
        self._formatter = ConnectorCapabilityManifestFormatter(character_budget)

    def _search_tool(self, tool: Tool, enabled: frozenset[str], manifest: ConnectorCapabilityManifest) -> Tool:
        code = "execute_code" in enabled
        description = CODEMODE_SEARCH_DESCRIPTION if code else DEFERRED_SEARCH_DESCRIPTION
        if code and "execute_tool" in enabled:
            description += " Use only the executors listed for each result."
        return platform_tool_descriptor(
            tool, description=self._formatter.format(f"{description}{_SCOPE_DESCRIPTION}", manifest),
            tags={"connectors", "gateway" if code else "deferred"},
        )

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        if not any(tool.name == "search_tools" for tool in tools):
            return tools
        enabled = self._routing.gateways
        if not enabled and not self._routing.caller_specific:
            return tuple(tool for tool in tools if tool.name not in _GATEWAY_TOOLS)
        registry = get_tool_exposure_runtime()
        authorization_scope = get_allowed_connector_tool_refs()
        try:
            candidates = await registry.gateway_candidates(authorization_scope, route="search")
        except ToolError:
            return tuple(tool for tool in tools if tool.name not in _GATEWAY_TOOLS)
        if self._routing.caller_specific:
            enabled = self._routing.unconditional_gateways.union(_available_gateways(candidates))
        manifest = self._manifest_service.derive(candidates)
        return tuple(
            self._search_tool(tool, enabled, manifest) if tool.name == "search_tools" else tool
            for tool in tools if tool.name not in _GATEWAY_TOOLS or tool.name in enabled
        )

    async def get_tool(
        self, name: str, call_next: GetToolNext, **options: Unpack[ToolLookup],
    ) -> Tool | None:
        tool = await call_next(name, **options)
        if tool is None or tool.name not in _GATEWAY_TOOLS:
            return tool
        enabled = self._routing.gateways
        if self._routing.caller_specific:
            registry = get_tool_exposure_runtime()
            try:
                candidates = await registry.gateway_candidates(get_allowed_connector_tool_refs(), route="search")
            except ToolError:
                return None
            enabled = self._routing.unconditional_gateways.union(_available_gateways(candidates))
        if tool.name not in enabled:
            return None
        return self._search_tool(tool, enabled, ConnectorCapabilityManifest(domains=())) if tool.name == "search_tools" else tool


def register_connector_search_tool(
    mcp: FastMCP, registrar: McpObservedToolRegistrar, provider: LocalProvider, routing: ProviderRouting,
) -> None:
    tool = registrar.register(
        search_tools,
        auth=None,
        name="search_tools",
        description=f"{DEFERRED_SEARCH_DESCRIPTION}{_SCOPE_DESCRIPTION}",
        tags={"connectors", "deferred"},
        meta={"version": "1.0.0"},
    )
    bind_platform_tool(mcp, tool)
    provider.add_transform(ConnectorSearchManifestTransform(routing, 1000))
