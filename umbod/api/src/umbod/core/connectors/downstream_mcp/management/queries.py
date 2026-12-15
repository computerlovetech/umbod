from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    NoAuthConnectorDefinition,
    uses_personal_oauth,
)
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorDefinitionList,
    ConnectorDefinitionMissing,
    ConnectorDefinitionStore,
    ConnectorHealthFound,
    ConnectorHealthMissing,
    ConnectorHealthStore,
    ConnectorIdQuery,
    CredentialFound,
    EncryptedCredentialStore,
    ToolCatalogFound,
    ToolCatalogMissing,
    ToolCatalogStore,
)
from umbod.core.publishing import ConnectorPublishingStore

from .inventory import DownstreamConnectorInventoryItem


class DownstreamConnectorQueries:
    def __init__(
        self,
        definitions: ConnectorDefinitionStore,
        credentials: EncryptedCredentialStore,
        catalogs: ToolCatalogStore,
        health: ConnectorHealthStore,
        publishing: ConnectorPublishingStore,
    ) -> None:
        self._definitions = definitions
        self._credentials = credentials
        self._catalogs = catalogs
        self._health = health
        self._publishing = publishing

    async def list(self) -> ConnectorDefinitionList:
        return await self._definitions.list()

    async def get(self, connector_id: str) -> ConnectorDefinition:
        result = await self._definitions.get(ConnectorIdQuery(connector_id=connector_id))
        if isinstance(result, ConnectorDefinitionMissing):
            raise DownstreamConnectorNotFoundError(connector_id)
        return result.definition

    async def inventory_item(self, definition: ConnectorDefinition) -> DownstreamConnectorInventoryItem:
        query = ConnectorIdQuery(connector_id=definition.connector_id)
        catalog = await self._catalogs.get(query)
        return DownstreamConnectorInventoryItem(
            definition=definition,
            icon_url=catalog.snapshot.first_server_icon_url if isinstance(catalog, ToolCatalogFound) else "",
            health=await self._health.get(query),
            published=await self._publishing.is_published(definition.connector_id),
        )

    async def credential_configured(self, definition: ConnectorDefinition) -> bool:
        if isinstance(definition, NoAuthConnectorDefinition) or uses_personal_oauth(definition):
            return False
        result = await self._credentials.get(ConnectorIdQuery(connector_id=definition.connector_id))
        return isinstance(result, CredentialFound)

    async def catalog(self, connector_id: str) -> ToolCatalogFound | ToolCatalogMissing:
        await self.get(connector_id)
        return await self._catalogs.get(ConnectorIdQuery(connector_id=connector_id))

    async def health(self, connector_id: str) -> ConnectorHealthFound | ConnectorHealthMissing:
        await self.get(connector_id)
        return await self._health.get(ConnectorIdQuery(connector_id=connector_id))
