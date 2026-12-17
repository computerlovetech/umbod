from umbod.config.connector_encryption import ConnectorCiphers
from umbod.config import InMemoryConnectorStoreConfig
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.core.persistence import PersistenceRuntime
from umbod.core.tool_exposure import ProviderExposureMap
from tests.support.tool_exposure import seed_provider_exposure
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
import asyncio
from collections.abc import Sequence
from typing import cast
from fastmcp import FastMCP
from starlette.applications import Starlette
from umbod.mcp.auth import MCPAuthProvider, MCPAuthProviderFactory
from umbod.mcp.connectors.native.tools import InMemoryConnectorToolRuntimeStateStore
from umbod.mcp.context import PublicAppConfig
from umbod.mcp.public_app import build_mcp, build_starlette_app, create_runtime_context
from umbod.mcp.runtime_options import ConnectorRuntimeOptions, ConnectorRuntimeSourceStores, resolve_connector_runtime
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.connectors.native.runtime import ConnectorRuntime, ConnectorToolMapping

def empty_connector_plugins(_include_diagnostics: bool = False) -> list[object]:
    return []


def runtime_options_from_kwargs(kwargs: dict[str, object]) -> ConnectorRuntimeOptions:
    kwargs.pop('connector_tool_runtime_state_store', None)
    if 'runtime_options' in kwargs:
        runtime_options = kwargs.pop('runtime_options')
        if not isinstance(runtime_options, ConnectorRuntimeOptions):
            raise TypeError('runtime_options must be ConnectorRuntimeOptions')
        if kwargs:
            unknown_keyword = next(iter(kwargs))
            raise TypeError(f"build_test_mcp() got an unexpected keyword argument '{unknown_keyword}'")
        return runtime_options
    runtime_options = ConnectorRuntimeOptions(connector_runtime=cast(ConnectorRuntime | None, kwargs.pop('connector_runtime', None)), connector_registrations=cast(Sequence[object] | None, kwargs.pop('connector_registrations', None)), connector_configuration_store=cast(ConnectorCurrentConfigurationStore | None, kwargs.pop('connector_configuration_store', None)), connector_publishing_store=cast(ConnectorPublishingStore | None, kwargs.pop('connector_publishing_store', None)), connector_tool_mappings=cast(Sequence[ConnectorToolMapping] | None, kwargs.pop('connector_tool_mappings', None)))
    if kwargs:
        unknown_keyword = next(iter(kwargs))
        raise TypeError(f"build_test_mcp() got an unexpected keyword argument '{unknown_keyword}'")
    return runtime_options

async def build_test_mcp(settings: MCPAppSettings | None=None, auth_provider: MCPAuthProvider | None=None, *, persistence: PersistenceRuntime | None = None, **kwargs: object) -> FastMCP:
    resolved_settings = settings or MCPAppSettings(mcp=MCPSettings(auth_mode="none", _env_file=None))
    connector_tool_runtime_state_store = cast(InMemoryConnectorToolRuntimeStateStore | None, kwargs.pop('connector_tool_runtime_state_store', None))
    group_permission_runtime_state = cast(InMemoryGroupConnectorToolPermissions | None, kwargs.pop('group_permission_runtime_state', None))
    persistence_runtime = persistence or ConfiguredPersistenceRuntimeProvider(resolved_settings.connector_store).create()
    await persistence_runtime.readiness.ensure_ready()
    if 'provider_exposure' in kwargs:
        policies = cast(ProviderExposureMap, kwargs.pop('provider_exposure'))
        await seed_provider_exposure(persistence_runtime.database, policies)
    resolved_runtime = await resolve_connector_runtime(resolved_settings, runtime_options_from_kwargs(kwargs), persistence_runtime)
    resolved_auth_provider = auth_provider or MCPAuthProviderFactory().create(resolved_settings)
    server = await build_mcp(resolved_settings, resolved_auth_provider, resolved_runtime, persistence_runtime, connector_tool_runtime_state_store, group_permission_runtime_state)
    if isinstance(resolved_settings.connector_store, InMemoryConnectorStoreConfig):
        for mapping in resolved_runtime.connector_tool_mappings:
            key = ConnectorToolRef(mapping.connector_id, mapping.operation_name)
            if connector_tool_runtime_state_store is not None:
                state = connector_tool_runtime_state_store.get_runtime_state(key)
                if state is None or state.status != 'enabled':
                    continue
            await server.capability_activation_store.set_status(
                CapabilityRef('native', key.connector_id, 'tool', key.operation_name), ActivationStatus.ENABLED,
            )
    return server

def create_test_mcp_http_app(settings: MCPAppSettings, auth_provider: MCPAuthProvider | None=None) -> Starlette:
    resolved_settings = settings.model_copy(
        update={"mcp": settings.mcp.model_copy(update={"metrics_enabled": False})}
    )

    async def _build() -> Starlette:
        persistence_runtime = ConfiguredPersistenceRuntimeProvider(resolved_settings.connector_store).create()
        await persistence_runtime.readiness.ensure_ready()
        config = PublicAppConfig(settings=resolved_settings, telemetry=create_configured_mcp_telemetry(resolved_settings), connector_runtime=await resolve_connector_runtime(resolved_settings, ConnectorRuntimeOptions(connector_registrations=[]), persistence_runtime), auth_provider=auth_provider, source_stores=ConnectorRuntimeSourceStores(), api_base_url=None, persistence_runtime=persistence_runtime)
        ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
        return await build_starlette_app(await create_runtime_context(config, downstream_client_factory=await create_configured_downstream_client_factory(config.settings, config.persistence_runtime.database, ciphers=ciphers), ciphers=ciphers))
    return asyncio.run(_build())
