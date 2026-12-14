from umbod.infrastructure import create_downstream_mcp_client_factory
from umbod.core.connectors.downstream_mcp.adapters.settings import downstream_mcp_infrastructure_settings_from_app_config
from umbod.core.connectors.downstream_mcp.stores import create_downstream_mcp_stores
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.persistence import Database
from umbod.mcp.connectors.downstream_mcp.ports import DownstreamClientFactory
from umbod.mcp.settings import MCPAppSettings


async def create_configured_downstream_client_factory(
    settings: MCPAppSettings, database: Database, *, ciphers: ConnectorCiphers,
) -> DownstreamClientFactory:
    infrastructure_settings = downstream_mcp_infrastructure_settings_from_app_config(settings)
    stores = await create_downstream_mcp_stores(
        ciphers.downstream_mcp, database,
        oauth_application_encryption_available=ciphers.oauth_application_encryption_available,
    )
    return create_downstream_mcp_client_factory(infrastructure_settings, stores.credentials)
