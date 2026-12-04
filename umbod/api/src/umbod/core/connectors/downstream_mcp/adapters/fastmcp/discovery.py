from collections.abc import Callable
from datetime import datetime
from time import monotonic

from pydantic import ValidationError

from umbod.core.connectors.downstream_mcp.discovery_evidence import (
    discovery_exception_evidence,
    discovery_failure_evidence,
)
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredTool,
    DiscoveryFailed,
    DiscoveryResult,
    DiscoverySucceeded,
    ToolCatalogSnapshot,
)
from ..tool_mapping import bind_tool
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools
from umbod.core.connectors.downstream_mcp.probe import (
    DiscoveredCapabilityTool,
    DownstreamMcpProbe,
    ProbeCapabilities,
    ProbeFailed,
)
from umbod.core.connectors.downstream_mcp.connection import connection_configuration_from_persisted_models


class FastMCPDownstreamDiscovery:
    def __init__(self, probe: DownstreamMcpProbe, timeout_seconds: float, clock: Callable[[], datetime]) -> None:
        if timeout_seconds <= 0:
            raise ValueError("discovery timeout must be positive")
        self._probe = probe
        self._clock = clock

    async def discover(self, command: DiscoverDownstreamTools) -> DiscoveryResult:
        attempted_at = self._clock()
        started_at = monotonic()
        configuration = connection_configuration_from_persisted_models(
            command.definition, command.credential, persist_refresh=True
        )
        result = await self._probe.probe(configuration)
        if isinstance(result, ProbeFailed):
            return DiscoveryFailed(
                connector_id=command.definition.connector_id, attempted_at=attempted_at,
                reason=result.code, evidence=result.evidence,
            )
        if not isinstance(result, ProbeCapabilities):
            return DiscoveryFailed(
                connector_id=command.definition.connector_id, attempted_at=attempted_at,
                reason="auth_rejected",
                evidence=discovery_failure_evidence("auth_rejected", "initialize", started_at, ()),
            )
        try:
            tools = tuple(self._bind_tool(command.definition.connector_id, tool) for tool in result.capabilities.tools)
            snapshot = ToolCatalogSnapshot(
                connector_id=command.definition.connector_id,
                discovered_at=attempted_at,
                tools=tools,
                server_icons=result.capabilities.server_icons,
                prompts=result.capabilities.prompts,
                resources=result.capabilities.resources,
                resource_templates=result.capabilities.resource_templates,
            )
            return DiscoverySucceeded(snapshot=snapshot)
        except (ValidationError, ValueError) as error:
            return DiscoveryFailed(
                connector_id=command.definition.connector_id, attempted_at=attempted_at,
                reason="invalid_mcp_protocol",
                evidence=discovery_failure_evidence(
                    "invalid_mcp_protocol", "validate_catalog", started_at, (discovery_exception_evidence(error),),
                ),
            )

    @staticmethod
    def _bind_tool(connector_id: str, tool: DiscoveredCapabilityTool) -> DiscoveredTool:
        return bind_tool(connector_id, tool)
