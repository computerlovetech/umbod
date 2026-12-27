from typing import Literal

from pydantic import MISSING

from umbod.core.administrator.connector_configuration.models import ConnectorReference
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    uses_personal_oauth,
)
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionReader
from umbod.core.connectors.sdk.installed.models import DeliveryStatus, InstalledOrigin, SourceOrigin
from umbod.core.connectors.sdk.managed.administrative_inventory import ManagedAdministrativeInventory
from umbod.core.connectors.sdk.managed.catalog_models import ManagedAction, ManagedStatus
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.publishing import ConnectorPublicationReader, PublishState

from ..models import AdministratorModel, ConnectorInventoryEntry, SdkReference


class Installation(AdministratorModel):
    distribution: str
    directory: str
    delivery_generation: int
    delivery_status: DeliveryStatus
    revision_enabled: bool


def installation(origin: SourceOrigin, *, revision_enabled: bool) -> Installation | MISSING:
    if isinstance(origin, InstalledOrigin):
        return Installation(
            distribution=origin.key.name, directory=origin.key.directory, delivery_generation=origin.generation,
            delivery_status=origin.status, revision_enabled=origin.selected and revision_enabled,
        )
    return MISSING


class ManagedInventoryEntry(ConnectorInventoryEntry):
    connector: SdkReference
    status: ManagedStatus
    configured: bool
    ready: bool
    available_actions: tuple[ManagedAction, ...]
    installation: Installation | MISSING = MISSING


def downstream_authorization_mode(definition: ConnectorDefinition) -> Literal["personal", "shared"]:
    return "personal" if uses_personal_oauth(definition) else "shared"


class CatalogConnectorInventory:
    def __init__(
        self,
        downstream_reader: ConnectorDefinitionReader,
        publication_reader: ConnectorPublicationReader,
        sdk: ManagedAdministrativeInventory,
    ) -> None:
        self._downstream_reader = downstream_reader
        self._publication_reader = publication_reader
        self._sdk = sdk

    async def list_connectors(self) -> tuple[ConnectorInventoryEntry, ...]:
        entries = await self._list_downstream()
        for summary in await self._sdk.list_connectors():
            item = summary.connector
            entries.append(ManagedInventoryEntry(
                connector=SdkReference(connector_kind="sdk", connector_id=sdk_permission_id(item.connector_id)),
                display_name=item.name,
                publication_state="published" if item.status == "published" else "unpublished",
                authorization_mode="shared",
                status=item.status, configured=item.configured, ready=summary.ready,
                available_actions=summary.available_actions,
                installation=installation(item.origin, revision_enabled=summary.revision_enabled),
            ))
        entries.sort(
            key=lambda entry: (
                entry.connector.connector_kind,
                entry.connector.connector_id,
            )
        )
        return tuple(entries)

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
