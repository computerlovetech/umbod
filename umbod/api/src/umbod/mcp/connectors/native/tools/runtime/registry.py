from asyncio import Lock
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from umbod.core.tool_exposure import ProviderExposureMap
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.tools.exposure import ProviderRouting, validate_provider_exposure

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from umbod.proxies import Model

from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.invocation import ConnectorInvocationDenied
from umbod.mcp.connectors.native.availability import NativeCapabilityAccess
from umbod.core.capabilities.descriptions import (
    ConnectorCapabilityDescriptionOverrideStore,
)
from umbod.core.publishing import (
    ConnectorPublishStateChanged,
    ConnectorPublishingStore,
)
from umbod.core.capabilities import (
    CapabilityActivation,
    CapabilityPermissionPolicy,
    CapabilityIdentity,
)
from umbod.core.connectors.native.capabilities import (
    ConnectorToolRuntimeStateReader,
    NativeCapabilityActivation,
    NativeCapabilityCatalog,
)
from umbod.core.connectors.native.runtime.tools import ConnectorToolMapping
from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.mcp.connectors.native.tools.infrastructure.authorization import (
    ConnectorToolAuthorizationScope,
)

from umbod.mcp.connectors.native.tools.infrastructure.client_notifications import (
    ToolListChangedClientNotifier,
)
from umbod.mcp.connectors.native.tools.runtime.ports import ConnectorToolExposureStrategy
from umbod.mcp.connectors.native.tools.invocation.runner import ConnectorToolInvocationRunner
from umbod.mcp.connectors.native.tools.invocation.ports import NativeToolExecutionAdmission
from umbod.mcp.connectors.native.tools.invocation.errors import ConnectorToolErrorFormatter
from umbod.mcp.connectors.native.tools.definition.naming import _mangle_tool_name
from umbod.mcp.connectors.native.tools.runtime.ports import RuntimeReconciliationResult
from umbod.mcp.connectors.native.tools.discovery.search import ConnectorToolSearchCandidate
from umbod.mcp.connectors.native.tools.runtime.native_capabilities import (
    NativeCapabilityRuntime,
    NativeCapabilitySearch,
    ensure_unique_candidates,
)
from umbod.mcp.signals.execution import McpToolExecutionPipelineFactory


@runtime_checkable
class PersonalToolNamespace(Protocol):
    async def is_personal_tool_name(self, name: str) -> bool: ...


class ConnectorToolGatewayProvider(Protocol):
    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]: ...

    async def configured_tool_name_claims(self) -> tuple[str, ...]: ...

    async def owns_tool(self, tool_name: str) -> bool: ...

    async def execute_tool(self, tool_name: str, arguments: Mapping[str, Any]) -> ToolResult: ...


@dataclass(frozen=True)
class ConnectorToolInvokerDependencies:
    error_formatter: ConnectorToolErrorFormatter
    execution_pipelines: McpToolExecutionPipelineFactory
    connector_display_names: Mapping[str, str]
    execution_admission: NativeToolExecutionAdmission


def create_connector_tool_invoker_factory(
    dependencies: ConnectorToolInvokerDependencies,
) -> Callable[[ConnectorToolMapping], ConnectorToolInvocationRunner]:
    def invoker_for_mapping(mapping: ConnectorToolMapping) -> ConnectorToolInvocationRunner:
        return ConnectorToolInvocationRunner(
            mapping=mapping,
            error_formatter=dependencies.error_formatter,
            execution_admission=dependencies.execution_admission,
            execution_pipeline=dependencies.execution_pipelines.create(
                dependencies.connector_display_names.get(mapping.connector_id, mapping.connector_id),
                result_is_error=lambda _result: False,
            ),
        )

    return invoker_for_mapping


@dataclass(frozen=True)
class _NativeRuntimeConfiguration:
    schemas: Mapping[str, type[Model]]
    configuration_store: ConnectorCurrentConfigurationStore
    publishing_store: ConnectorPublishingStore
    mappings: Sequence[ConnectorToolMapping]
    display_names: Mapping[str, str]
    error_formatter: ConnectorToolErrorFormatter
    execution_pipelines: McpToolExecutionPipelineFactory
    client_notifier: ToolListChangedClientNotifier
    runtime_state_store: ConnectorToolRuntimeStateReader
    exposure_strategy: ConnectorToolExposureStrategy
    capability_descriptions: Mapping[str, str]
    description_overrides: ConnectorCapabilityDescriptionOverrideStore
    execution_authorization_scope: Callable[[], ConnectorToolAuthorizationScope]
    execution_activation: CapabilityActivation
    execution_permissions: CapabilityPermissionPolicy


@dataclass
class _RegistryState:
    schemas: Mapping[str, type[Model]]
    client_notifier: ToolListChangedClientNotifier
    exposure_strategy: ConnectorToolExposureStrategy
    gateway_providers: list[ConnectorToolGatewayProvider]
    native: NativeCapabilityRuntime
    search: NativeCapabilitySearch
    reconciliation_lock: Lock
    exposure_invalidated: bool


def _create_native_runtime(
    configuration: _NativeRuntimeConfiguration,
) -> NativeCapabilityRuntime:
    access = NativeCapabilityAccess(
        configuration.schemas, configuration.configuration_store, configuration.publishing_store,
        NativeCapabilityActivation(configuration.runtime_state_store),
        configuration.execution_activation, configuration.execution_permissions,
    )

    async def admit_execution(identity: CapabilityIdentity) -> None:
        tool_ref = ConnectorToolRef(identity.connector_id, identity.capability_key)
        try:
            allowed = configuration.execution_authorization_scope().allows(tool_ref)
        except Exception:
            raise ConnectorInvocationDenied("Connector invocation denied") from None
        if not allowed:
            raise ConnectorInvocationDenied("Connector invocation denied")
        await access.admit(identity)

    invoker_factory = create_connector_tool_invoker_factory(
        ConnectorToolInvokerDependencies(
            error_formatter=configuration.error_formatter,
            execution_pipelines=configuration.execution_pipelines,
            connector_display_names=configuration.display_names,
            execution_admission=admit_execution,
        )
    )
    return NativeCapabilityRuntime(
        NativeCapabilityCatalog.from_mappings(configuration.mappings),
        access.discovery,
        invoker_factory,
        admit_execution,
    )


def _create_registry_state(configuration: _NativeRuntimeConfiguration) -> _RegistryState:
    native = _create_native_runtime(configuration)
    return _RegistryState(
        configuration.schemas,
        configuration.client_notifier,
        configuration.exposure_strategy,
        [],
        native,
        NativeCapabilitySearch(
            native, configuration.display_names, configuration.capability_descriptions,
            configuration.description_overrides,
        ),
        Lock(),
        False,
    )


class _RegistryReconciliation:
    _state: _RegistryState

    @asynccontextmanager
    async def _reconciliation(self, recover_exposure: bool) -> AsyncIterator[None]:
        async with self._state.reconciliation_lock:
            try:
                if recover_exposure and self._state.exposure_invalidated:
                    await self._reconcile_all()
                yield
            except Exception:
                self._state.exposure_invalidated = True
                self._state.search.invalidate()
                for connector_id in self._state.native.catalog.connector_ids():
                    self._state.exposure_strategy.reconcile_connector(connector_id, ())
                raise

    async def refresh_discovery(self) -> None:
        await self.reconcile_all()

    async def reconcile_all(self) -> None:
        async with self._reconciliation(recover_exposure=False):
            await self._reconcile_all()

    async def _reconcile_all(self) -> None:
        projections = [
            (connector_id, await self._state.native.eligible_mappings(connector_id))
            for connector_id in self._state.native.catalog.connector_ids()
        ]
        await self._state.search.refresh()
        for connector_id, mappings in projections:
            self._state.exposure_strategy.reconcile_connector(connector_id, mappings)
        self._state.exposure_invalidated = False

    async def reconcile_connector(self, connector_id: str) -> None:
        async with self._reconciliation(recover_exposure=True):
            mappings = await self._state.native.eligible_mappings(connector_id)
            await self._state.search.refresh()
            self._state.exposure_strategy.reconcile_connector(connector_id, mappings)

    async def handle_publish_state_changed(self, event: ConnectorPublishStateChanged) -> None:
        await self.reconcile_connector(event.connector_id)

    async def reconcile_runtime_state(self, key: ConnectorToolRef) -> RuntimeReconciliationResult:
        async with self._reconciliation(recover_exposure=True):
            return await self._reconcile_runtime_state(key)

    async def _reconcile_runtime_state(self, key: ConnectorToolRef) -> RuntimeReconciliationResult:
        identity = CapabilityIdentity(
            connector_kind="native",
            connector_id=key.connector_id,
            capability_kind="tool",
            capability_key=key.operation_name,
        )
        try:
            tool_name = self._state.native.catalog.resolve_binding(identity).public_tool_name
        except LookupError:
            tool_name = _mangle_tool_name(key.connector_id, key.operation_name)
        mappings = await self._state.native.eligible_mappings(key.connector_id)
        await self._state.search.refresh()
        return self._state.exposure_strategy.reconcile_runtime_state(
            key.connector_id, tool_name, mappings
        )


class _RegistryGateway:
    _state: _RegistryState
    routing: ProviderRouting
    _direct_only: frozenset[str]

    def replace_exposure(self, policies: ProviderExposureMap) -> None:
        validate_provider_exposure(policies, self._direct_only)
        self.routing.replace(policies)

    async def admit_execution(self, identity: CapabilityIdentity) -> None:
        await self._state.native.admit_execution(identity)

    def add_gateway_provider(self, provider: ConnectorToolGatewayProvider) -> None:
        self._state.gateway_providers.append(provider)

    async def _validate_configured_name_claims(self) -> None:
        names: set[str] = set()
        for capability in await self._state.native.catalog.list_capabilities():
            if capability.identity.capability_kind != "tool":
                continue
            name = self._state.native.catalog.resolve_binding(capability.identity).public_tool_name
            if name in names:
                raise ToolError("Tool is not available")
            names.add(name)
        checked_providers: list[ConnectorToolGatewayProvider] = []
        for provider in self._state.gateway_providers:
            if isinstance(provider, PersonalToolNamespace):
                for name in names:
                    if await provider.is_personal_tool_name(name):
                        raise ToolError("Tool is not available")
            for name in await provider.configured_tool_name_claims():
                if name in names:
                    raise ToolError("Tool is not available")
                for previous in checked_providers:
                    if isinstance(previous, PersonalToolNamespace) and await previous.is_personal_tool_name(name):
                        raise ToolError("Tool is not available")
                names.add(name)
            checked_providers.append(provider)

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
        result = await self._state.native.execute(tool_name, arguments, authorization_scope)
        if result is not None:
            return result
        for provider in self._state.gateway_providers:
            if await provider.owns_tool(tool_name):
                return await provider.execute_tool(tool_name, arguments)
        raise ToolError(f"Unknown tool: '{tool_name}'")

    async def eligible_search_candidates(
        self,
        authorization_scope: ConnectorToolAuthorizationScope,
    ) -> list[ConnectorToolSearchCandidate]:
        candidates = await self._state.search.candidates(authorization_scope)
        await self._validate_configured_name_claims()
        for provider in self._state.gateway_providers:
            for candidate in await provider.eligible_search_candidates():
                ref = ConnectorToolRef(candidate.connector_id, candidate.operation_name)
                if not authorization_scope.allows(ref) and isinstance(provider, PersonalToolNamespace):
                    if await provider.is_personal_tool_name(candidate.tool_name):
                        continue
                candidates.append(candidate)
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


class _RegistryMetadata:
    _state: _RegistryState

    @property
    def client_notifier(self) -> ToolListChangedClientNotifier:
        return self._state.client_notifier

    def configuration_schema_for_connector(self, connector_id: str) -> type[Model] | None:
        return self._state.schemas.get(connector_id)


class RuntimeConnectorToolRegistry(
    _RegistryReconciliation, _RegistryGateway, _RegistryMetadata
):
    def __init__(self, *,
        routing: ProviderRouting,
        direct_only: frozenset[str],
        schemas: Mapping[str, type[Model]],
        connector_display_names: Mapping[str, str],
        connector_capability_descriptions: Mapping[str, str],
        connector_configuration_store: ConnectorCurrentConfigurationStore,
        connector_publishing_store: ConnectorPublishingStore,
        connector_tool_mappings: Sequence[ConnectorToolMapping],
        capability_description_overrides: ConnectorCapabilityDescriptionOverrideStore,
        error_formatter: ConnectorToolErrorFormatter,
        execution_pipelines: McpToolExecutionPipelineFactory,
        execution_authorization_scope: Callable[[], ConnectorToolAuthorizationScope],
        execution_activation: CapabilityActivation,
        execution_permissions: CapabilityPermissionPolicy,
        client_notifier: ToolListChangedClientNotifier,
        connector_tool_runtime_state_store: ConnectorToolRuntimeStateReader,
        exposure_strategy: ConnectorToolExposureStrategy,
    ) -> None:
        self.routing = routing
        self._direct_only = direct_only
        configuration = _NativeRuntimeConfiguration(
            schemas, connector_configuration_store, connector_publishing_store,
            connector_tool_mappings, connector_display_names, error_formatter,
            execution_pipelines, client_notifier, connector_tool_runtime_state_store,
            exposure_strategy,
            connector_capability_descriptions, capability_description_overrides,
            execution_authorization_scope, execution_activation, execution_permissions,
        )
        self._state = _create_registry_state(configuration)
