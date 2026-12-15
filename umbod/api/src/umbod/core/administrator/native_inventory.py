from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from umbod.core.configuration.persistence.stores.reads import (
    plan_configuration_presence_reads,
)
from umbod.core.connectors.native.models import ConnectorMetadata, NonEmptyString
from umbod.core.connectors.native.registry import (
    ConnectorDefinitionFilter,
    ConnectorRegistry,
)
from umbod.core.persistence import Database
from umbod.core.persistence.plan import ReadPlan
from umbod.core.publishing import ConnectorPublicationReader
from umbod.core.publishing.stores.reads import (
    PublicationReadState,
    SupportsPlannedPublicationReads,
    plan_publication_reads,
)
from umbod.proxies import Model


class NativeConnectorNotFound(LookupError):
    pass


class NativeExtension(Model):
    source: Literal["built-in", "user-supplied"]


type NativeStatus = Literal["unconfigured", "draft", "published", "unpublished"]
type NativeAction = Literal["configure", "publish", "unpublish"]
_ACTIONS: dict[NativeStatus, tuple[NativeAction, ...]] = {
    "unconfigured": ("configure",),
    "draft": ("configure", "publish"),
    "published": ("configure", "unpublish"),
    "unpublished": ("configure", "publish"),
}


class NativeConnectorSummary(Model):
    id: NonEmptyString
    display_name: NonEmptyString
    description: NonEmptyString
    icon_data_url: str = Field(default="", exclude_if=lambda value: not value)
    extension: NativeExtension
    publication_status: NativeStatus
    available_actions: tuple[NativeAction, ...]


async def _summary(
    connector: ConnectorMetadata, publishing: ConnectorPublicationReader, configured: set[str],
) -> NativeConnectorSummary:
    status: NativeStatus
    if await publishing.is_published(connector.id):
        status = "published"
    elif await publishing.was_previously_published(connector.id):
        status = "unpublished"
    else:
        status = "draft" if connector.id in configured else "unconfigured"
    return NativeConnectorSummary(
        id=connector.id, display_name=connector.display_name, description=connector.description,
        icon_data_url=connector.icon_data_url or "", extension=NativeExtension(source=connector.extension.source),
        publication_status=status, available_actions=_ACTIONS[status],
    )


@dataclass(frozen=True)
class NativeInventory:
    registry: ConnectorRegistry
    database: Database
    publishing: ConnectorPublicationReader

    async def list_connectors(self) -> tuple[NativeConnectorSummary, ...]:
        definitions = self.registry.list_connector_definitions(ConnectorDefinitionFilter(availability="available"))
        return await self._read(tuple(item.metadata for item in definitions))

    async def read_summary(self, connector_id: str) -> NativeConnectorSummary:
        definition = self.registry.get_connector_definition(connector_id, ConnectorDefinitionFilter(availability="available"))
        if definition is None:
            raise NativeConnectorNotFound(connector_id)
        return (await self._read((definition.metadata,)))[0]

    async def _read(self, connectors: tuple[ConnectorMetadata, ...]) -> tuple[NativeConnectorSummary, ...]:
        if not connectors:
            return ()
        ids = tuple(item.id for item in connectors)
        plan = ReadPlan()
        configurations = plan_configuration_presence_reads(plan, ids)
        publishing = self.publishing
        publications = (
            plan_publication_reads(plan, ids)
            if isinstance(publishing, SupportsPlannedPublicationReads) and publishing.can_plan_publication_reads(self.database)
            else ()
        )
        async with self.database.read_session() as session:
            results = await plan.execute(session)
        if publications:
            publishing = PublicationReadState(tuple(row for handle in publications for row in results.get(handle)))
        configured = {row.connector_id for handle in configurations for row in results.get(handle)}
        return tuple([await _summary(item, publishing, configured) for item in connectors])
