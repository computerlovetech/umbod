from typing import Protocol

from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.connectors.native.models import ConnectorMetadata
from umbod.core.publishing import ConnectorPublishingStore
from umbod.rest.connectors.native.schemas import (
    ConnectorListItemResponse,
)
from umbod.rest.connectors.publication import native_available_actions, resolve_publication_status


class ConnectorPresentationService(Protocol):
    async def list_item(self, connector: ConnectorMetadata) -> ConnectorListItemResponse: ...


class StoreBackedConnectorPresentationService:
    def __init__(
        self,
        configuration_store: ConnectorCurrentConfigurationStore,
        publishing_store: ConnectorPublishingStore,
    ) -> None:
        self._configuration_store = configuration_store
        self._publishing_store = publishing_store

    async def list_item(self, connector: ConnectorMetadata) -> ConnectorListItemResponse:
        status = await resolve_publication_status(
            connector_id=connector.id,
            publishing_store=self._publishing_store,
            is_configured=await self._configuration_store.get_current_configuration(connector.id)
            is not None,
        )
        return ConnectorListItemResponse(
            id=connector.id,
            display_name=connector.display_name,
            description=connector.description,
            icon_data_url=connector.icon_data_url,
            extension={"source": connector.extension.source},
            publication_status=status,
            available_actions=native_available_actions(status),
        )