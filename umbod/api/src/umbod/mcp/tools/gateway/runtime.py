from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult

from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.core.tool_exposure import BuiltinProvider, ProviderExposureMap
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.connectors.invocation_route import invocation_route
from umbod.mcp.tools.exposure import ProviderRouting
from umbod.mcp.tools.internal import InternalToolProvider

from .authorization import ManagedConnectorTools, ConnectorToolAuthorizationScope
from .ports import GatewayProvider, PersonalToolNamespace, ScopedGatewayProvider
from .sandbox import FastMcpMontyCodeModeAdapter
from .search import ConnectorToolSearch, ConnectorToolSearchCandidate, eligible_code_names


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


type NamespaceOwner = GatewayProvider | None


@dataclass(frozen=True, slots=True)
class _ReservedNamespace:
    matches: Callable[[str], bool]
    owner: NamespaceOwner

    def allows(self, source: ScopedGatewayProvider, name: str) -> bool:
        if not self.matches(name):
            return True
        return isinstance(source, MountedProvider) and source.provider is self.owner


class ToolExposureRuntime:
    def __init__(
        self, routing: ProviderRouting,
        search: ConnectorToolSearch, code_mode_adapter: FastMcpMontyCodeModeAdapter,
    ) -> None:
        self.search = search
        self.code_mode_adapter = code_mode_adapter
        self.routing = routing
        self._providers: list[ScopedGatewayProvider] = []
        self._namespaces: list[_ReservedNamespace] = []
        self._filesystem: MountedProvider | None = None

    def reserve_namespace(self, matches: Callable[[str], bool], owner: NamespaceOwner) -> None:
        self._namespaces.append(_ReservedNamespace(matches, owner))

    def _allows_name(self, source: ScopedGatewayProvider, name: str) -> bool:
        return all(namespace.allows(source, name) for namespace in self._namespaces)

    def replace_exposure(self, policies: ProviderExposureMap) -> None:
        self.routing.replace(policies)

    def mount_filesystem(self, provider: InternalToolProvider) -> None:
        if type(provider) is not InternalToolProvider or provider.owner is not BuiltinProvider.FILESYSTEM:
            raise ValueError("Expected the filesystem provider")
        if self._filesystem is not None:
            raise ValueError("Filesystem provider already mounted")
        self._filesystem = MountedProvider(provider)
        self.add_scoped_provider(self._filesystem)

    def add_gateway_provider(self, provider: GatewayProvider) -> None:
        self.add_scoped_provider(MountedProvider(provider))

    def add_scoped_provider(self, provider: ScopedGatewayProvider) -> None:
        self._providers.append(provider)

    async def _configured_names(self) -> set[str]:
        names: set[str] = set()
        namespaces: list[PersonalToolNamespace] = []
        for source in self._providers:
            provider = source.provider if isinstance(source, MountedProvider) else source
            if isinstance(provider, PersonalToolNamespace):
                for name in names:
                    if await provider.is_personal_tool_name(name):
                        raise ToolError("Tool is not available")
            for name in await source.configured_tool_name_claims():
                if not self._allows_name(source, name):
                    continue
                if name in names:
                    raise ToolError("Tool is not available")
                for previous in namespaces:
                    if await previous.is_personal_tool_name(name):
                        raise ToolError("Tool is not available")
                names.add(name)
            if isinstance(provider, PersonalToolNamespace):
                namespaces.append(provider)
        return names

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
        if route not in ("execute_tool", "execute_code"):
            raise ToolError("Unknown tool or tool not available")
        routes = await self._routes(authorization_scope, route)
        if tool_name not in routes:
            raise ToolError("Unknown tool or tool not available")
        provider, _ = routes[tool_name]
        with invocation_route.set("deferred" if route == "execute_tool" else "code_mode"):
            result = await provider.execute_tool(tool_name, arguments, authorization_scope)
        if result is None:
            raise ToolError("Unknown tool or tool not available")
        return result

    def _authorized_candidate(
        self, provider: ScopedGatewayProvider, candidate: ConnectorToolSearchCandidate,
        scope: ConnectorToolAuthorizationScope,
    ) -> bool:
        if not isinstance(scope, ManagedConnectorTools):
            return True
        if provider is self._filesystem:
            return not current_request_connector_scope()
        if candidate.connector_id.startswith("internal:"):
            return False
        return scope.allows(ConnectorToolRef(candidate.connector_id, candidate.operation_name))

    async def _candidates(
        self, authorization_scope: ConnectorToolAuthorizationScope,
    ) -> list[tuple[ScopedGatewayProvider, ConnectorToolSearchCandidate]]:
        candidates = [
            (provider, candidate)
            for provider in self._providers
            for candidate in await provider.eligible_search_candidates(authorization_scope)
            if self._allows_name(provider, candidate.tool_name)
            and self._authorized_candidate(provider, candidate, authorization_scope)
        ]
        ensure_unique_candidates([candidate for _, candidate in candidates])
        return candidates

    async def eligible_search_candidates(
        self, authorization_scope: ConnectorToolAuthorizationScope,
    ) -> list[ConnectorToolSearchCandidate]:
        await self._configured_names()
        return [candidate for _, candidate in await self._candidates(authorization_scope)]

    async def gateway_candidates(
        self, authorization_scope: ConnectorToolAuthorizationScope, *,
        route: Literal["search", "execute_tool", "execute_code"],
    ) -> list[ConnectorToolSearchCandidate]:
        routes = await self._routes(authorization_scope, route)
        return [candidate for _, candidate in routes.values()]

    async def _routes(
        self, authorization_scope: ConnectorToolAuthorizationScope, route: Literal["search", "execute_tool", "execute_code"],
    ) -> dict[str, tuple[ScopedGatewayProvider, ConnectorToolSearchCandidate]]:
        configured = await self._configured_names()
        candidates = await self._candidates(authorization_scope)
        aliases = eligible_code_names([candidate for _, candidate in candidates], configured)
        available: dict[str, tuple[ScopedGatewayProvider, ConnectorToolSearchCandidate]] = {}
        scope = current_request_connector_scope()
        for provider, candidate in candidates:
            if scope and candidate.connector_id != scope:
                continue
            policy = self.routing.resolve(candidate.connector_id, candidate.operation_name)
            executors = policy.executors
            if not executors or (route != "search" and route not in executors):
                continue
            alias = ""
            if policy.mode == "code_mode":
                if candidate.tool_name not in aliases:
                    continue
                alias = aliases[candidate.tool_name]
            available[candidate.tool_name] = provider, candidate.model_copy(update={
                "executors": executors,
                "code_function_name": alias if alias != candidate.tool_name else "",
            })
        return available
