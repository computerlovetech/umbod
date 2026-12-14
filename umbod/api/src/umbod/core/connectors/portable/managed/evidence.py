from operator import not_

from pydantic import Field, TypeAdapter, ValidationError

from umbod.core.capabilities.descriptions import CapabilityDescription
from umbod.core.persistence import AllFields, Equals, Query, ReadSession, Unordered

from ..draft_validation.models import PortableToolDescription
from .catalog_models import ManagedToolInventory, ManagedToolInventoryAvailable, ManagedToolInventoryUnavailable
from .models import InactiveConnectorSnapshot, ManagedHttpRequirement
from .schema import (
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID,
    MANAGED_TOOL_CATALOG_TABLE,
    ManagedCapabilityDescriptionRow,
    ManagedToolCatalogRow,
    ManagedToolDescriptions,
)
from .runtime_schema import portable_runtime_schema_supported
from .tool_names import portable_tool_is_addressable


def runtime_inventory_tools(inventory: ManagedToolInventory) -> tuple[PortableToolDescription, ...]:
    if not isinstance(inventory, ManagedToolInventoryAvailable):
        return ()
    names = {tool.operation_name for tool in inventory.tools}
    if len(names) != len(inventory.tools) or not all(
        portable_tool_is_addressable(tool.operation_name) and portable_runtime_schema_supported(tool.input_schema)
        for tool in inventory.tools
    ):
        return ()
    return inventory.tools


class _PinnedToolDescriptions(ManagedToolDescriptions):
    http_requirements: dict[str, ManagedHttpRequirement] = Field(default_factory=dict, max_length=16, exclude_if=not_)


def tool_catalog_row(connector_id: str, snapshot: InactiveConnectorSnapshot) -> ManagedToolCatalogRow:
    return ManagedToolCatalogRow.from_descriptions(
        connector_id, _PinnedToolDescriptions(
            tools=list(snapshot.tools), http_operations_sha256=snapshot.http_operations_sha256,
            token_headers={target.target_id: target.token_headers for target in snapshot.http_targets if target.token_headers},
            http_requirements={
                target.target_id: ManagedHttpRequirement(authentication=target.authentication, scopes=target.scopes)
                for target in snapshot.http_targets if target.authentication != "unspecified"
            },
        ),
    )


def interpret_tool_inventory(value: object) -> ManagedToolInventory:
    try:
        descriptions = _PinnedToolDescriptions.model_validate(value)
    except ValidationError:
        return ManagedToolInventoryUnavailable.NOT_SAVED
    return ManagedToolInventoryAvailable(
        tuple(descriptions.tools), descriptions.http_operations_sha256, descriptions.token_headers,
        descriptions.http_requirements,
    )


async def read_tool_inventory(session: ReadSession, identifier: str) -> ManagedToolInventory:
    row = await session.find_one(
        MANAGED_TOOL_CATALOG_TABLE,
        Query(Equals(MANAGED_TOOL_CATALOG_CONNECTOR_ID, identifier), AllFields(), Unordered()),
    )
    if row is None:
        return ManagedToolInventoryUnavailable.NOT_SAVED
    return interpret_tool_inventory(row.tool_keys)


_AUTHORED_DESCRIPTION = TypeAdapter(CapabilityDescription)


def authored_description_row(identifier: str, description: CapabilityDescription) -> ManagedCapabilityDescriptionRow:
    return ManagedCapabilityDescriptionRow(
        connector_id=identifier, description=_AUTHORED_DESCRIPTION.validate_python(description),
    )


def interpret_authored_description(value: str) -> CapabilityDescription | None:
    try:
        return _AUTHORED_DESCRIPTION.validate_python(value)
    except ValidationError:
        return None


async def read_authored_description(session: ReadSession, identifier: str) -> CapabilityDescription | None:
    row = await session.find_one(
        MANAGED_CAPABILITY_DESCRIPTION_TABLE,
        Query(Equals(CAPABILITY_DESCRIPTION_CONNECTOR_ID, identifier), AllFields(), Unordered()),
    )
    return None if row is None else interpret_authored_description(row.description)
