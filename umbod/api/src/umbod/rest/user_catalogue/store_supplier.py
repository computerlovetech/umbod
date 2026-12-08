from umbod.core.connectors.downstream_mcp.stores import (
    DownstreamMcpStores,
    create_downstream_mcp_stores,
)
from umbod.core.persistence import PersistenceRuntime
from umbod.config.connector_encryption import ConnectorCiphers


class ConfiguredPersonalCatalogueStoreSupplier:
    def __init__(self, ciphers: ConnectorCiphers, persistence_runtime: PersistenceRuntime) -> None:
        self.ciphers = ciphers
        self.persistence_runtime = persistence_runtime

    async def create(self) -> DownstreamMcpStores:
        await self.persistence_runtime.readiness.ensure_ready()
        return await create_downstream_mcp_stores(
            self.ciphers.downstream_mcp, self.persistence_runtime.database,
            oauth_application_encryption_available=self.ciphers.oauth_application_encryption_available,
        )
