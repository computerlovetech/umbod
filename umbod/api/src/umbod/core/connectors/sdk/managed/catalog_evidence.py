from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from umbod.proxies import Model

from .capabilities import ManagedCapabilities
from .http_inventory import HTTP_INVENTORY, HttpCatalogFields, decode_http_catalog, encode_http_catalog
from .inventory_registry import MANAGED_TARGETS
from .schema import CatalogCapabilities, ManagedCatalogEvidence
from .target_inventory import InventoryKind, InventoryRegistry, TargetDeclaration, TargetEvidence, TargetGroup, TargetInventory


@dataclass(frozen=True, slots=True)
class CatalogCodec[D: TargetDeclaration, Fields: Model]:
    key: InventoryKind[D]
    fields: type[Fields]
    encode: Callable[[TargetGroup[D]], Fields]
    decode: Callable[[Fields], TargetEvidence]


@dataclass(frozen=True, slots=True)
class CatalogEvidence[Record: CatalogCapabilities]:
    inventory: InventoryRegistry
    record: type[Record]
    codecs: tuple[CatalogCodec[Any, Any], ...]

    def __post_init__(self) -> None:
        keys = {codec.key for codec in self.codecs}
        if len(keys) != len(self.codecs) or keys != set(self.inventory.kinds):
            raise ValueError("Incomplete catalog evidence registration")
        remaining = set(self.record.model_fields) - {"capabilities"}
        for codec in self.codecs:
            if not issubclass(self.record, codec.fields) or not remaining.issuperset(codec.fields.model_fields):
                raise ValueError("Invalid catalog evidence fields")
            remaining.difference_update(codec.fields.model_fields)
        if remaining:
            raise ValueError("Missing catalog evidence fields")

    def encode(self, capabilities: ManagedCapabilities, targets: TargetInventory) -> Record:
        self.inventory.require_complete(targets)
        values: dict[str, object] = {"capabilities": capabilities}
        for codec in self.codecs:
            part = codec.encode(targets.for_kind(codec.key))
            values.update({name: getattr(part, name) for name in codec.fields.model_fields})
        return self.record.model_validate(values)

    def decode(self, record: Record) -> tuple[TargetEvidence, ...]:
        evidence: list[TargetEvidence] = []
        for codec in self.codecs:
            part = codec.decode(record)
            if part.key is not codec.key:
                raise ValueError("Mismatched catalog evidence")
            evidence.append(part)
        return tuple(evidence)


HTTP_CATALOG = CatalogCodec(HTTP_INVENTORY, HttpCatalogFields, encode_http_catalog, decode_http_catalog)
CATALOG_EVIDENCE = CatalogEvidence(MANAGED_TARGETS, ManagedCatalogEvidence, (HTTP_CATALOG,))
