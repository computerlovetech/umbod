from collections.abc import Callable, Sequence

from fastmcp import FastMCP
from fastmcp.server.providers import LocalProvider

from umbod.core.connectors.native.runtime.tools import ConnectorToolMapping
from umbod.core.persistence import Database
from umbod.core.system_settings.provider_exposure import read_provider_exposure
from umbod.core.tool_exposure import BuiltinProvider, ProviderExposureMap
from umbod.mcp.administrator.gateway import ADMINISTRATOR_PROVIDERS
from umbod.mcp.settings import MCPAppSettings
from umbod.mcp.agent_behaviour.visibility import DiagnosticVisibilityMiddleware
from umbod.mcp.connectors.native.tools.definition.naming import _tool_name
from umbod.mcp.connectors.native.tools.file_input import uploaded_file_parameter_name
from umbod.mcp.filesystem import FilesystemVisibilityMiddleware
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools.gateway.composition import install_tool_exposure
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime
from umbod.mcp.tools.internal import InternalToolProvider


async def public_exposure(database: Database, settings: MCPAppSettings) -> ProviderExposureMap:
    policies = await read_provider_exposure(database)
    if settings.mcp_administrator.hosting != "shared" or not settings.feature_toggles.mcp_administrator_enabled:
        for provider in ADMINISTRATOR_PROVIDERS:
            policies.pop(provider.value.key, None)
    return policies


def install_public_tool_exposure(
    server: FastMCP, publisher: McpInvocationPublisher, policies: ProviderExposureMap,
    mappings: Sequence[ConnectorToolMapping], timeout_seconds: float,
) -> ToolExposureRuntime:
    direct_only = frozenset(
        f"connector:{mapping.connector_id}" for mapping in mappings
        if uploaded_file_parameter_name(mapping.operation) is not None
    )
    return install_tool_exposure(
        server, publisher, policies, direct_only=direct_only, timeout_seconds=timeout_seconds,
        tool_identities={_tool_name(mapping): (mapping.connector_id, mapping.operation_name) for mapping in mappings},
    )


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
