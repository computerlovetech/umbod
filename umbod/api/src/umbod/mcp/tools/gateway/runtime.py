from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult

from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.core.tool_exposure import ProviderExposureMap
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.tools.exposure import ProviderRouting, validate_provider_exposure

from .authorization import ConnectorToolAuthorizationScope
from .ports import GatewayProvider, PersonalToolNamespace, ScopedGatewayProvider
from .sandbox import FastMcpMontyCodeModeAdapter
from .search import ConnectorToolSearch, ConnectorToolSearchCandidate


def ensure_unique_candidates(candidates: Sequence[ConnectorToolSearchCandidate]) -> None:
    candidate_names: set[str] = set()
    for candidate in candidates:
        if candidate.tool_name in candidate_names:
            raise ToolError(f"public_tool_name_conflict:{candidate.tool_name}")
        candidate_names.add(candidate.tool_name)


@dataclass(frozen=True)
class MountedProvider:
    provider: GatewayProvider

    async def configured_tool_name_claims(self) -> tuple[str, ...]:
        return await self.provider.configured_tool_name_claims()

    async def eligible_search_candidates(
        self, authorization_scope: ConnectorToolAuthorizationScope,
    ) -> list[ConnectorToolSearchCandidate]:
        candidates = await self.provider.eligible_search_candidates()
        if not isinstance(self.provider, PersonalToolNamespace):
            return candidates
        return [
            candidate for candidate in candidates
            if authorization_scope.allows(ConnectorToolRef(candidate.connector_id, candidate.operation_name))
            or not await self.provider.is_personal_tool_name(candidate.tool_name)
        ]

    async def execute_tool(
        self, tool_name: str, arguments: Mapping[str, Any], authorization_scope: ConnectorToolAuthorizationScope,
    ) -> ToolResult | None:
        del authorization_scope
        if await self.provider.owns_tool(tool_name):
            return await self.provider.execute_tool(tool_name, arguments)
        return None


class ToolExposureRuntime:
    def __init__(
        self, routing: ProviderRouting, direct_only: frozenset[str],
        search: ConnectorToolSearch, code_mode_adapter: FastMcpMontyCodeModeAdapter,
    ) -> None:
        self.search = search
        self.code_mode_adapter = code_mode_adapter
        self.routing = routing
        self._direct_only = direct_only
        self._providers: list[ScopedGatewayProvider] = []

    def replace_exposure(self, policies: ProviderExposureMap) -> None:
        validate_provider_exposure(policies, self._direct_only)
        self.routing.replace(policies)

    def add_gateway_provider(self, provider: GatewayProvider) -> None:
        self.add_scoped_provider(MountedProvider(provider))

    def add_scoped_provider(self, provider: ScopedGatewayProvider) -> None:
        self._providers.append(provider)

    async def _validate_configured_name_claims(self) -> None:
        names: set[str] = set()
        namespaces: list[PersonalToolNamespace] = []
        for source in self._providers:
            provider = source.provider if isinstance(source, MountedProvider) else source
            if isinstance(provider, PersonalToolNamespace):
                for name in names:
                    if await provider.is_personal_tool_name(name):
                        raise ToolError("Tool is not available")
            for name in await source.configured_tool_name_claims():
                if name in names:
                    raise ToolError("Tool is not available")
                for previous in namespaces:
                    if await previous.is_personal_tool_name(name):
                        raise ToolError("Tool is not available")
                names.add(name)
            if isinstance(provider, PersonalToolNamespace):
                namespaces.append(provider)

    async def execute_tool(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        authorization_scope: ConnectorToolAuthorizationScope,
    ) -> ToolResult:
        return await self.execute_gateway_tool(tool_name, arguments, authorization_scope, route="execute_tool")

    async def execute_gateway_tool(
        self, tool_name: str, arguments: Mapping[str, Any], authorization_scope: ConnectorToolAuthorizationScope,
        *, route: Literal["execute_tool", "execute_code"],
    ) -> ToolResult:
        candidates = await self.gateway_candidates(authorization_scope, route=route)
        if not any(candidate.tool_name == tool_name for candidate in candidates):
            raise ToolError("Unknown tool or tool not available")
        for provider in self._providers:
            result = await provider.execute_tool(tool_name, arguments, authorization_scope)
            if result is not None:
                return result
        raise ToolError(f"Unknown tool: '{tool_name}'")

    async def eligible_search_candidates(
        self, authorization_scope: ConnectorToolAuthorizationScope,
    ) -> list[ConnectorToolSearchCandidate]:
        await self._validate_configured_name_claims()
        candidates: list[ConnectorToolSearchCandidate] = []
        for provider in self._providers:
            candidates.extend(await provider.eligible_search_candidates(authorization_scope))
        ensure_unique_candidates(candidates)
        return candidates

    async def gateway_candidates(
        self, authorization_scope: ConnectorToolAuthorizationScope, *,
        route: Literal["search", "execute_tool", "execute_code"],
    ) -> list[ConnectorToolSearchCandidate]:
        candidates = await self.eligible_search_candidates(authorization_scope)
        available: list[ConnectorToolSearchCandidate] = []
        scope = current_request_connector_scope()
        for candidate in candidates:
            if scope and candidate.connector_id != scope:
                continue
            policy = self.routing.resolve(candidate.connector_id, candidate.operation_name)
            executors = policy.executors
            if not executors or (route != "search" and route not in executors):
                continue
            available.append(candidate.model_copy(update={
                "executors": executors,
                "code_function_name": candidate.code_function_name if policy.mode == "code_mode" else "",
            }))
        return available
