from typing import Literal

from umbod.core.administrator.connector_configuration.models import ConnectorReference
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    uses_personal_oauth,
)
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionReader
from umbod.core.connectors.native.registry import (
    ConnectorDefinitionFilter,
    ConnectorRegistry,
)
from umbod.core.connectors.portable.managed.ports import ManagedConnectorCatalogStore
from umbod.core.identity.portable import portable_permission_id
from umbod.core.publishing import ConnectorPublicationReader, PublishState

from ..models import ConnectorInventoryEntry, PortableReference


def downstream_authorization_mode(definition: ConnectorDefinition) -> Literal["personal", "shared"]:
    return "personal" if uses_personal_oauth(definition) else "shared"


class CatalogConnectorInventory:
    def __init__(
        self,
        native_registry: ConnectorRegistry,
        downstream_reader: ConnectorDefinitionReader,
        publication_reader: ConnectorPublicationReader,
        portable: ManagedConnectorCatalogStore,
    ) -> None:
        self._native_registry = native_registry
        self._downstream_reader = downstream_reader
        self._publication_reader = publication_reader
        self._portable = portable

    async def list_connectors(self) -> tuple[ConnectorInventoryEntry, ...]:
        entries = await self._list_native()
        entries.extend(await self._list_downstream())
        for item in await self._portable.list_connectors():
            identity = portable_permission_id(item.connector_id)
            entries.append(ConnectorInventoryEntry(
                connector=PortableReference(connector_kind="portable", connector_id=identity),
                display_name=item.name,
                publication_state=await self._publication_state(identity),
                authorization_mode="shared",
            ))
        entries.sort(
            key=lambda entry: (
                entry.connector.connector_kind,
                entry.connector.connector_id,
            )
        )
        return tuple(entries)

    async def _list_native(self) -> list[ConnectorInventoryEntry]:
        definitions = self._native_registry.list_connector_definitions(
            ConnectorDefinitionFilter(availability="registered")
        )
        return [
            ConnectorInventoryEntry(
                connector=ConnectorReference(
                    connector_kind="native", connector_id=item.metadata.id
                ),
                display_name=item.metadata.display_name,
                publication_state=await self._publication_state(item.metadata.id),
                authorization_mode="shared",
            )
            for item in definitions
        ]

    async def _list_downstream(self) -> list[ConnectorInventoryEntry]:
        definitions = await self._downstream_reader.list()
        return [
            ConnectorInventoryEntry(
                connector=ConnectorReference(
                    connector_kind="downstream_mcp", connector_id=item.connector_id
                ),
                display_name=item.display_name,
                publication_state=await self._publication_state(item.connector_id),
                authorization_mode=downstream_authorization_mode(item),
            )
            for item in definitions.definitions
        ]

    async def _publication_state(self, connector_id: str) -> PublishState:
        if await self._publication_reader.is_published(connector_id):
            return "published"
        return "unpublished"
