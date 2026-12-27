from collections import defaultdict
from dataclasses import dataclass
from uuid import UUID

from umbod.core.capabilities.domain import AbsentCapabilityOutputSchema, PresentCapabilityOutputSchema
from umbod.core.connectors.sdk.draft_validation.models import DeclaredOutputSchema, ValidatedToolSnapshot
from umbod.core.connectors.sdk.managed.capabilities import ManagedCapability
from umbod.core.connectors.sdk.managed.runtime_projection import SdkCapabilityDescriptor
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions.runtime import ConnectorGrants

from .models import CatalogueCapability, CatalogueConnector, CatalogueToolCapability


@dataclass(frozen=True, slots=True)
class SdkCatalogueSource:
    descriptors: tuple[SdkCapabilityDescriptor, ...]
    grants: ConnectorGrants

    async def list_connectors(self) -> tuple[CatalogueConnector, ...]:
        grouped: dict[UUID, list[SdkCapabilityDescriptor]] = defaultdict(list)
        for entry in self.descriptors:
            item = entry.capability
            if self.grants.allows_sdk_capability(sdk_permission_id(entry.connector_id), item.kind, item.key):
                grouped[entry.connector_id].append(entry)
        return tuple(_connector(entries) for entries in grouped.values())


def _connector(entries: list[SdkCapabilityDescriptor]) -> CatalogueConnector:
    first = entries[0]
    return CatalogueConnector(
        connector_id=sdk_permission_id(first.connector_id), kind="sdk",
        display_name=first.connector_name, ownership="shared",
        capability_description=first.connector_capability_description,
        capabilities=tuple(
            _capability(item) for item in sorted(
                (entry.capability for entry in entries), key=lambda item: (item.kind, item.key),
            )
        ),
    )


def _capability(item: ManagedCapability) -> CatalogueCapability | CatalogueToolCapability:
    if isinstance(item.declaration, ValidatedToolSnapshot):
        output = item.declaration.output_schema
        return CatalogueToolCapability(
            kind="tool", key=item.key, name=item.name, description=item.description, input_schema=item.input_schema,
            output_schema=PresentCapabilityOutputSchema(schema=output.json_schema)
            if isinstance(output, DeclaredOutputSchema) else AbsentCapabilityOutputSchema(),
        )
    return CatalogueCapability(kind=item.kind, key=item.key, name=item.name, description=item.description)
