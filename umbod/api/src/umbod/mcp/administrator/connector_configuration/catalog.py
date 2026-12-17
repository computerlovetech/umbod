from collections.abc import Callable

from umbod.core.administrator.connector_configuration import ConnectorReference
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.native.capabilities import NativeCapabilityCatalog
from umbod.core.connectors.native.registry import (
    ConnectorDefinitionFilter,
    ConnectorRegistry,
)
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
        native: Callable[[], ConnectorRegistry],
        downstream_definitions: ConnectorDefinitionStore,
        downstream_catalogs: ToolCatalogStore,
    ) -> None:
        self._native = native
        self._downstream_definitions = downstream_definitions
        self._downstream_catalog = StoreBackedDownstreamCapabilityCatalog(
            downstream_definitions, downstream_catalogs
        )

    def requires_direct_tools(self, connector: ConnectorReference) -> bool:
        if connector.connector_kind != "native":
            return False
        definition = self._native().get_connector_definition(
            connector.connector_id, ConnectorDefinitionFilter(availability="registered"),
        )
        return definition is None or definition.requires_direct_tools

    async def has_connector(self, connector: ConnectorReference) -> bool:
        if connector.connector_kind == "native":
            return self._native().get_connector_definition(
                connector.connector_id,
                ConnectorDefinitionFilter(availability="registered"),
            ) is not None
        return isinstance(
            await self._downstream_definitions.get(
                ConnectorIdQuery(connector_id=connector.connector_id)
            ),
            ConnectorDefinitionFound,
        )

    async def list_capabilities(
        self, connector: ConnectorReference
    ) -> tuple[CapabilityIdentity, ...]:
        if connector.connector_kind == "native":
            definition = self._native().get_connector_definition(
                connector.connector_id,
                ConnectorDefinitionFilter(availability="registered"),
            )
            if definition is None:
                return ()
            capabilities = await NativeCapabilityCatalog.from_definition(
                definition
            ).list_capabilities()
        else:
            capabilities = await self._downstream_catalog.list_connector_capabilities(
                connector.connector_id
            )
        return tuple(capability.identity for capability in capabilities)
