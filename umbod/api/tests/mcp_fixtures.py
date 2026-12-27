import asyncio

from fastmcp import FastMCP
from starlette.applications import Starlette

from tests.support.tool_exposure import seed_provider_exposure
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.persistence import PersistenceRuntime
from umbod.core.tool_exposure import ProviderExposureMap
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.mcp.auth import MCPAuthProvider, MCPAuthProviderFactory
from umbod.mcp.context import PublicAppConfig
from umbod.mcp.public_app import build_mcp, build_starlette_app, create_runtime_context
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry


async def build_test_mcp(
    settings: MCPAppSettings | None = None,
    auth_provider: MCPAuthProvider | None = None,
    *,
    persistence: PersistenceRuntime | None = None,
    provider_exposure: ProviderExposureMap | None = None,
    group_permission_runtime_state: InMemoryGroupConnectorToolPermissions | None = None,
) -> FastMCP:
    resolved_settings = settings or MCPAppSettings(mcp=MCPSettings(auth_mode="none", _env_file=None))
    persistence_runtime = persistence or ConfiguredPersistenceRuntimeProvider(resolved_settings.connector_store).create()
    await persistence_runtime.readiness.ensure_ready()
    if provider_exposure is not None:
        await seed_provider_exposure(persistence_runtime.database, provider_exposure)
    resolved_auth_provider = auth_provider or MCPAuthProviderFactory().create(resolved_settings)
    return await build_mcp(resolved_settings, resolved_auth_provider, persistence_runtime, group_permission_runtime_state)


def create_test_mcp_http_app(settings: MCPAppSettings, auth_provider: MCPAuthProvider | None = None) -> Starlette:
    resolved_settings = settings.model_copy(
        update={"mcp": settings.mcp.model_copy(update={"metrics_enabled": False})}
    )

    async def _build() -> Starlette:
        persistence_runtime = ConfiguredPersistenceRuntimeProvider(resolved_settings.connector_store).create()
        await persistence_runtime.readiness.ensure_ready()
        config = PublicAppConfig(
            settings=resolved_settings,
            telemetry=create_configured_mcp_telemetry(resolved_settings),
            auth_provider=auth_provider,
            api_base_url=None,
            persistence_runtime=persistence_runtime,
            group_permission_runtime_state=None,
        )
        ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
        context = await create_runtime_context(
            config,
            downstream_client_factory=await create_configured_downstream_client_factory(
                config.settings, persistence_runtime.database, ciphers=ciphers,
            ),
            ciphers=ciphers,
        )
        return await build_starlette_app(context)

    return asyncio.run(_build())
