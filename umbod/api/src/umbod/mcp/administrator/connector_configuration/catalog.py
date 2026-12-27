from umbod.core.administrator.connector_configuration import ConnectorReference
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.downstream_mcp.catalog import (
    StoreBackedDownstreamCapabilityCatalog,
)
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorDefinitionFound,
    ConnectorDefinitionStore,
    ConnectorIdQuery,
    ToolCatalogStore,
)


class AdministratorConfigurationCatalog:
    def __init__(
        self,
        downstream_definitions: ConnectorDefinitionStore,
        downstream_catalogs: ToolCatalogStore,
    ) -> None:
        self._downstream_definitions = downstream_definitions
        self._downstream_catalog = StoreBackedDownstreamCapabilityCatalog(
            downstream_definitions, downstream_catalogs
        )

    async def has_connector(self, connector: ConnectorReference) -> bool:
        return isinstance(
            await self._downstream_definitions.get(
                ConnectorIdQuery(connector_id=connector.connector_id)
            ),
            ConnectorDefinitionFound,
        )

    async def list_capabilities(
        self, connector: ConnectorReference
    ) -> tuple[CapabilityIdentity, ...]:
        capabilities = await self._downstream_catalog.list_connector_capabilities(connector.connector_id)
        return tuple(capability.identity for capability in capabilities)
