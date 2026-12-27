from hashlib import sha256
from typing import TYPE_CHECKING, Self

from pydantic import ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from umbod.core.capabilities.descriptions import CapabilityDescription
from umbod.core.persistence import AllFields, Query, ReadSession, Unordered

from ..queries import matches_text
from ..validation import json_snapshot
from .capabilities import ManagedCapability
from .catalog_models import ManagedInventory, ManagedInventoryAvailable, ManagedInventoryUnavailable
from .catalog_evidence import CATALOG_EVIDENCE
from .models import InactiveConnectorSnapshot
from .schema import (
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_INVENTORY_CONNECTOR_ID,
    MANAGED_INVENTORY_TABLE,
    ManagedCapabilityDescriptionRow,
    ManagedCatalogEvidence,
    ManagedInventoryRow,
)

if TYPE_CHECKING:
    from .pinned_source import EffectiveSdkPin


def runtime_capabilities(inventory: ManagedInventory) -> tuple[ManagedCapability, ...]:
    if not isinstance(inventory, ManagedInventoryAvailable) or not inventory.capabilities.supported:
        return ()
    return inventory.capabilities.entries


def _digest(value: object) -> str:
    return sha256(json_snapshot(value).encode("ascii")).hexdigest()


def snapshot_digest(snapshot: InactiveConnectorSnapshot, pin: "EffectiveSdkPin") -> str:
    revision = pin.revision
    return _digest((
        str(revision.draft_id), str(revision.revision_id), revision.source_sha256, pin.profile_id,
        snapshot.declared_connector_id, snapshot.display_name, snapshot.description,
        snapshot.configuration_schema_json, snapshot.capability_description,
        [(group.key.kind, [(item.target_id, item.description) for item in group.declarations])
         for group in snapshot.targets.groups],
        CATALOG_EVIDENCE.encode(snapshot.capabilities, snapshot.targets).model_dump(mode="json"),
    ))


class InventoryRecord(ManagedCatalogEvidence):
    model_config = ConfigDict(extra="forbid", strict=True)

    parameter_order: tuple[tuple[str, ...], ...]
    snapshot_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    checksum: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def restore_parameter_order(self) -> Self:
        for tool, names in zip(self.capabilities.tools, self.parameter_order, strict=True):
            properties = tool.input_schema.get("properties", {})
            if not isinstance(properties, dict) or len(names) != len(properties) or set(names) != properties.keys():
                raise ValueError("Invalid managed tool parameter order")
            if names:
                tool.input_schema["properties"] = {key: properties[key] for key in names}
        return self

    def inventory(self) -> ManagedInventoryAvailable:
        return ManagedInventoryAvailable(self.capabilities, CATALOG_EVIDENCE.decode(self))


def inventory_row(
    connector_id: str, snapshot: InactiveConnectorSnapshot, pin: "EffectiveSdkPin",
) -> ManagedInventoryRow:
    record = CATALOG_EVIDENCE.encode(snapshot.capabilities, snapshot.targets).model_dump(mode="json")
    record["parameter_order"] = [list(tool.input_schema.get("properties", {})) for tool in snapshot.capabilities.tools]
    record["snapshot_sha256"] = snapshot_digest(snapshot, pin)
    record["checksum"] = _digest(record)
    return ManagedInventoryRow(connector_id=connector_id, tool_keys=record)


def decode_inventory_record(value: object) -> InventoryRecord | ManagedInventoryUnavailable:
    try:
        record = InventoryRecord.model_validate_json(json_snapshot(value))
        if record.checksum == _digest(record.model_dump(mode="json", exclude={"checksum"})):
            return record
    except (TypeError, ValueError, RecursionError):
        return ManagedInventoryUnavailable.NOT_SAVED
    return ManagedInventoryUnavailable.NOT_SAVED


def inventory_tool_names(value: object) -> tuple[str, ...]:
    if not isinstance(value, dict) or value.get("checksum") != _digest({
        key: item for key, item in value.items() if key != "checksum"
    }):
        raise ValueError("Invalid managed inventory checksum")
    capabilities = value.get("capabilities")
    tools = capabilities.get("tools") if isinstance(capabilities, dict) else None
    if not isinstance(tools, list):
        raise ValueError("Missing managed tools")
    names = tuple(
        tool["operation_name"] for tool in tools
        if isinstance(tool, dict) and isinstance(tool.get("operation_name"), str) and tool["operation_name"].strip()
    )
    if len(set(names)) != len(tools):
        raise ValueError("Invalid managed tool identities")
    return names


def interpret_inventory(value: object) -> ManagedInventory:
    record = decode_inventory_record(value)
    return record.inventory() if isinstance(record, InventoryRecord) else record


async def read_inventory_record(session: ReadSession, identifier: str) -> InventoryRecord | ManagedInventoryUnavailable:
    row = await session.find_one(
        MANAGED_INVENTORY_TABLE,
        Query[ManagedInventoryRow, ManagedInventoryRow](
            matches_text(MANAGED_INVENTORY_CONNECTOR_ID, identifier), AllFields(), Unordered(),
        ),
    )
    if row is None:
        return ManagedInventoryUnavailable.NOT_SAVED
    return decode_inventory_record(row.tool_keys)


async def read_inventory(session: ReadSession, identifier: str) -> ManagedInventory:
    record = await read_inventory_record(session, identifier)
    return record.inventory() if isinstance(record, InventoryRecord) else record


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
        Query[ManagedCapabilityDescriptionRow, ManagedCapabilityDescriptionRow](
            matches_text(CAPABILITY_DESCRIPTION_CONNECTOR_ID, identifier), AllFields(), Unordered(),
        ),
    )
    return None if row is None else interpret_authored_description(row.description)
