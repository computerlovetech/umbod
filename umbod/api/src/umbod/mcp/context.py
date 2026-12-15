from umbod.mcp.telemetry import McpTelemetryDependencies

from dataclasses import dataclass

from fastmcp import FastMCP
from fastmcp.server.auth import AuthProvider
from starlette.applications import Starlette

from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.persistence import PersistenceRuntime
from umbod.mcp.connectors.native.tools import InMemoryConnectorToolRuntimeStateStore
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp.runtime_options import (
    ConnectorRuntimeSourceStores,
    ConnectorRuntimeStateSourceStrategy,
    ConnectorStorePair,
)
from umbod.mcp.settings import MCPAppSettings


@dataclass(frozen=True)
class PublicAppConfig:
    settings: MCPAppSettings
    connector_runtime: ConnectorRuntime
    source_stores: ConnectorRuntimeSourceStores
    stateless_http: bool
    api_base_url: str | None
    persistence_runtime: PersistenceRuntime
    telemetry: McpTelemetryDependencies
    auth_provider: AuthProvider | None = None
    connector_tool_runtime_state_store: InMemoryConnectorToolRuntimeStateStore | None = None
    group_permission_runtime_state: InMemoryGroupConnectorToolPermissions | None = None


@dataclass(frozen=True)
class PublicAppRuntimeContext:
    mcp: FastMCP
    http_app: Starlette
    telemetry: McpTelemetryDependencies
    settings: MCPAppSettings
    connector_runtime: ConnectorRuntime
    connector_tool_runtime_state_store: InMemoryConnectorToolRuntimeStateStore
    group_permission_runtime_state: InMemoryGroupConnectorToolPermissions | None
    target_stores: ConnectorStorePair
    source_strategy: ConnectorRuntimeStateSourceStrategy
    api_base_url: str | None
    persistence_runtime: PersistenceRuntime
