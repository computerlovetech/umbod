from collections.abc import Callable

from fastmcp import FastMCP
from fastmcp.server.providers import LocalProvider

from umbod.core.persistence import Database
from umbod.core.system_settings.provider_exposure import read_provider_exposure
from umbod.core.tool_exposure import BuiltinProvider, ProviderExposureMap
from umbod.mcp.administrator.gateway import ADMINISTRATOR_PROVIDERS
from umbod.mcp.settings import MCPAppSettings
from umbod.mcp.agent_behaviour.visibility import DiagnosticVisibilityMiddleware
from umbod.mcp.filesystem import FilesystemVisibilityMiddleware
from umbod.mcp.tools.exposure import hosted_exposure
from umbod.mcp.tools.internal import InternalToolProvider


async def public_exposure(database: Database, settings: MCPAppSettings) -> ProviderExposureMap:
    policies = await read_provider_exposure(database)
    hosted = {BuiltinProvider.FILESYSTEM, BuiltinProvider.AGENT_BEHAVIOUR}
    if settings.mcp_administrator.hosting == "shared" and settings.feature_toggles.mcp_administrator_enabled:
        hosted.update(ADMINISTRATOR_PROVIDERS)
    keys = frozenset(provider.value.key for provider in hosted)
    connectors = frozenset(key for key in policies if key.startswith("connector:"))
    return hosted_exposure(policies, keys | connectors, settings.mcp.tool_exposure_default_mode)


def filesystem_provider(
    server: FastMCP, filesystem: LocalProvider, enabled: Callable[[str], bool],
) -> InternalToolProvider:
    return InternalToolProvider(
        server, filesystem, enabled, owner=BuiltinProvider.FILESYSTEM, visibility=FilesystemVisibilityMiddleware,
    )


def diagnostics_provider(server: FastMCP, enabled: Callable[[str], bool]) -> InternalToolProvider:
    return InternalToolProvider(
        server, server.local_provider, enabled,
        owner=BuiltinProvider.AGENT_BEHAVIOUR, visibility=DiagnosticVisibilityMiddleware,
    )
