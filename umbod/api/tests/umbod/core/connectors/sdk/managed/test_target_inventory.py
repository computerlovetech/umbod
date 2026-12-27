from collections.abc import Mapping
from dataclasses import dataclass, replace

import pytest
from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from tests.support.sdk_inventory import tool_capabilities
from umbod.core.connectors.sdk.managed.capabilities import ManagedCapabilities
from umbod.core.connectors.sdk.contracts import SdkManifest
from umbod.core.connectors.sdk.draft_validation.models import ValidatedManifestSnapshot
from umbod.core.connectors.sdk.managed.catalog_evidence import HTTP_CATALOG, CatalogCodec, CatalogEvidence
from umbod.core.connectors.sdk.managed.schema import ManagedCatalogEvidence
from umbod.proxies import Model
from umbod.core.connectors.sdk.managed.catalog_models import ManagedInventoryAvailable
from umbod.core.connectors.sdk.managed.http_inventory import HTTP_INVENTORY, HttpCatalogEvidence
from umbod.core.connectors.sdk.managed.inventory_registry import MANAGED_TARGETS
from umbod.core.connectors.sdk.managed.target_inventory import InventoryKind, InventoryRegistry, TargetGroup, TargetInventory


@dataclass(frozen=True)
class _Lookup:
    target_id: str
    description: str
    limit: int


def _project(snapshot: ValidatedManifestSnapshot) -> TargetGroup[_Lookup]:
    return _LOOKUP.group((_Lookup("shared", snapshot.display_name, 5),), "lookup-v1")


def _matches(manifest: SdkManifest, group: TargetGroup[_Lookup]) -> bool:
    return group.declarations == (_Lookup("shared", manifest["display_name"], 5),) and group.operations_digest == "lookup-v1"


def _matches_candidate(manifest: SdkManifest, snapshot: ValidatedManifestSnapshot) -> bool:
    return manifest["display_name"] == snapshot.display_name


_LOOKUP = InventoryKind(TargetKindId("lookup"), _Lookup, _project, _matches, _matches_candidate)
_REGISTRY = InventoryRegistry((_LOOKUP, HTTP_INVENTORY))


@pytest.fixture
def snapshot() -> ValidatedManifestSnapshot:
    return ValidatedManifestSnapshot(
        manifest_version=2, connector_id="records", display_name="Records", description="Read records",
        capability_description="Read records", tools=tool_capabilities("read", "Read", {}).tools,
        configuration_check_handler_id="configuration_check", configuration_schema_json="{}",
        http_targets={"shared": "Read records", "archive": "Read history"},
    )


@pytest.fixture
def manifest() -> SdkManifest:
    return SdkManifest(
        manifest_version=2, connector_id="records", display_name="Records", description="Read records",
        capability_description="Read records", tools=[], configuration_schema={}, configuration_check_handler_id="check",
        http_targets={"archive": "Read history", "shared": "Read records"},
    )


def test_inventory_qualifies_shared_ids_and_checks_each_kind(
    snapshot: ValidatedManifestSnapshot, manifest: SdkManifest,
) -> None:
    inventory = _REGISTRY.project(snapshot)

    assert inventory.references == (
        TargetRef(HTTP_INVENTORY.kind, "archive"), TargetRef(HTTP_INVENTORY.kind, "shared"), TargetRef(_LOOKUP.kind, "shared"),
    )
    assert inventory.for_kind(_LOOKUP).declarations[0].limit == 5
    assert inventory == InventoryRegistry((HTTP_INVENTORY, _LOOKUP)).project(snapshot)
    assert _REGISTRY.matches(manifest, inventory)
    assert _REGISTRY.matches_candidate(manifest, snapshot)
    assert not MANAGED_TARGETS.matches(manifest, inventory)

    manifest["display_name"] = "Changed"
    assert not _REGISTRY.matches(manifest, inventory)
    assert not _REGISTRY.matches_candidate(manifest, snapshot)
    assert MANAGED_TARGETS.matches(manifest, MANAGED_TARGETS.project(snapshot))


def test_absent_kind_is_not_an_empty_declaration_set(manifest: SdkManifest) -> None:
    manifest["http_targets"] = {}
    empty = TargetInventory((HTTP_INVENTORY.group((), ""),))

    assert not empty.references
    assert MANAGED_TARGETS.matches(manifest, empty)
    assert not MANAGED_TARGETS.matches(manifest, TargetInventory(()))
    assert not _REGISTRY.matches(manifest, empty)
    with pytest.raises(ValueError, match="Missing managed target kind"):
        empty.for_kind(replace(HTTP_INVENTORY))
    with pytest.raises(ValueError, match="Incomplete managed target inventory"):
        MANAGED_TARGETS.require_complete(TargetInventory((replace(HTTP_INVENTORY).group((), ""),)))


def test_duplicate_declarations_and_kinds_are_rejected() -> None:
    target = _Lookup("shared", "Read", 5)
    with pytest.raises(ValueError, match=r"Duplicate managed target$"):
        _LOOKUP.group((target, replace(target, limit=1)), "")
    with pytest.raises(ValueError, match="Duplicate managed target kind"):
        InventoryRegistry((_LOOKUP, replace(_LOOKUP)))
    with pytest.raises(ValueError, match="Duplicate managed target kind"):
        TargetInventory((_LOOKUP.group((), ""), _LOOKUP.group((target,), "")))


def test_catalog_restoration_requires_exact_evidence_and_canonical_order(snapshot: ValidatedManifestSnapshot) -> None:
    http = MANAGED_TARGETS.project(snapshot).for_kind(HTTP_INVENTORY)
    evidence = HttpCatalogEvidence.from_group(http)
    descriptions = {"shared": "Read records", "archive": "Read history"}

    assert ManagedInventoryAvailable(ManagedCapabilities.from_manifest(snapshot), (evidence,)).restore(HTTP_INVENTORY, descriptions) == http
    for invalid in ((), (evidence, evidence)):
        with pytest.raises(ValueError, match="Missing or duplicate managed target evidence"):
            ManagedInventoryAvailable(ManagedCapabilities.from_manifest(snapshot), invalid).restore(HTTP_INVENTORY, descriptions)
    with pytest.raises(ValueError, match="Invalid stored HTTP targets"):
        replace(evidence, token_headers={"unknown": {"key": "X-Key"}}).restore(descriptions)
    with pytest.raises(ValueError, match="target_id"):
        evidence.restore({"invalid id": "Not a target"})


def test_runtime_rejects_mismatched_operation_evidence(snapshot: ValidatedManifestSnapshot, manifest: SdkManifest) -> None:
    group = MANAGED_TARGETS.project(snapshot).for_kind(HTTP_INVENTORY)
    altered = TargetInventory((replace(group, operations_digest="a" * 64),))
    assert not MANAGED_TARGETS.matches(manifest, altered)


class _LookupFields(Model):
    limits: dict[str, int]


class _MixedRecord(_LookupFields, ManagedCatalogEvidence):
    pass


@dataclass(frozen=True)
class _LookupEvidence:
    limits: dict[str, int]

    @property
    def key(self) -> InventoryKind[_Lookup]:
        return _LOOKUP

    def restore(self, descriptions: Mapping[str, str]) -> TargetGroup[_Lookup]:
        return _LOOKUP.group(tuple(_Lookup(name, descriptions[name], limit) for name, limit in self.limits.items()), "lookup-v1")


def test_catalog_codecs_round_trip_shared_ids_and_require_unique_field_ownership(snapshot: ValidatedManifestSnapshot) -> None:
    lookup = CatalogCodec(
        _LOOKUP, _LookupFields,
        lambda group: _LookupFields(limits={item.target_id: item.limit for item in group.declarations}),
        lambda fields: _LookupEvidence(fields.limits),
    )
    registry = CatalogEvidence(_REGISTRY, _MixedRecord, (lookup, HTTP_CATALOG))
    targets = _REGISTRY.project(snapshot)
    stored = registry.encode(ManagedCapabilities.from_manifest(snapshot), targets).model_dump()
    assert stored["limits"] == {"shared": 5}
    restored = ManagedInventoryAvailable(ManagedCapabilities.from_manifest(snapshot), registry.decode(_MixedRecord.model_validate(stored)))
    for group in targets.groups:
        assert restored.restore(group.key, {item.target_id: item.description for item in group.declarations}) == group
    with pytest.raises(ValueError, match="Incomplete"):
        replace(registry, codecs=(HTTP_CATALOG,))
    other = replace(HTTP_INVENTORY, kind=TargetKindId("other"))
    with pytest.raises(ValueError, match="Invalid catalog evidence fields"):
        CatalogEvidence(
            InventoryRegistry((other, HTTP_INVENTORY)), ManagedCatalogEvidence,
            (replace(HTTP_CATALOG, key=other), HTTP_CATALOG),
        )
