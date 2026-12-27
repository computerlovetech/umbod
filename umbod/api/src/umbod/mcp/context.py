from umbod.mcp.telemetry import McpTelemetryDependencies

from dataclasses import dataclass

from fastmcp import FastMCP
from fastmcp.server.auth import AuthProvider
from starlette.applications import Starlette

from umbod.core.persistence import PersistenceRuntime
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp.settings import MCPAppSettings


@dataclass(frozen=True)
class PublicAppConfig:
    settings: MCPAppSettings
    api_base_url: str | None
    persistence_runtime: PersistenceRuntime
    telemetry: McpTelemetryDependencies
    auth_provider: AuthProvider | None = None
    group_permission_runtime_state: InMemoryGroupConnectorToolPermissions | None = None


@dataclass(frozen=True)
class PublicAppRuntimeContext:
    mcp: FastMCP
    http_app: Starlette
    telemetry: McpTelemetryDependencies
    settings: MCPAppSettings
    group_permission_runtime_state: InMemoryGroupConnectorToolPermissions | None
    api_base_url: str | None
    persistence_runtime: PersistenceRuntime
