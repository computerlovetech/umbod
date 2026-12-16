from collections import defaultdict
from dataclasses import dataclass
from uuid import UUID

from umbod.core.capabilities.domain import AbsentCapabilityOutputSchema
from umbod.core.permissions.runtime import ConnectorGrants
from umbod.core.connectors.portable.managed.runtime_projection import PortableToolDescriptor
from umbod.core.identity.portable import portable_permission_id

from .models import CatalogueConnector, CatalogueToolCapability


@dataclass(frozen=True, slots=True)
class PortableCatalogueSource:
    descriptors: tuple[PortableToolDescriptor, ...]
    grants: ConnectorGrants

    async def list_connectors(self) -> tuple[CatalogueConnector, ...]:
        grouped: dict[UUID, list[PortableToolDescriptor]] = defaultdict(list)
        for entry in self.descriptors:
            if self.grants.allows_portable_tool(portable_permission_id(entry.connector_id), entry.tool.operation_name):
                grouped[entry.connector_id].append(entry)
        return tuple(_connector(entries) for entries in grouped.values())


def _connector(entries: list[PortableToolDescriptor]) -> CatalogueConnector:
    first = entries[0]
    return CatalogueConnector(
        connector_id=portable_permission_id(first.connector_id), kind="portable",
        display_name=first.connector_name, ownership="shared",
        capability_description=first.connector_capability_description,
        capabilities=tuple(
            CatalogueToolCapability(
                kind="tool", key=entry.tool.operation_name, name=entry.tool.operation_name,
                description=entry.tool.description, input_schema=entry.tool.input_schema,
                output_schema=AbsentCapabilityOutputSchema(),
            )
            for entry in sorted(entries, key=lambda item: item.tool.operation_name)
        ),
    )
