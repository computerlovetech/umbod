from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from umbod.core.connectors.portable.drafts import DraftReceipt
from umbod.core.connectors.portable.managed.binding_management import (
    BindingGroup, BindingManagement, BindingSelection, BindingStrategy, Removal, SavedBinding,
)
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.pinned_source import EffectivePortablePin, PinnedTargets
from umbod.core.connectors.portable.managed.target_inventory import InventoryRegistry, TargetInventory
from umbod.core.persistence import Database, ReadSession
from umbod.proxies import Model


class _SearchMetadata(Model):
    index: str


class _LookupMetadata(Model):
    region: str


@pytest.mark.asyncio
async def test_binding_management_qualifies_identical_ids_and_routes_removal(catalog_database: Database) -> None:
    connector, revision = uuid4(), uuid4()
    left = replace(HTTP_INVENTORY, kind=TargetKindId("lookup"))
    right = replace(HTTP_INVENTORY, kind=TargetKindId("search"))
    declaration = ManagedHttpTargetDeclaration(target_id="shared", description="Shared name")
    targets = TargetInventory((left.group((declaration,), ""), right.group((declaration,), "")))
    scope = PinnedTargets(EffectivePortablePin(DraftReceipt(uuid4(), revision, "0" * 64), "default"), targets)
    inventory = InventoryRegistry((left, right))
    removed: list[tuple[TargetKindId, BindingSelection]] = []

    async def find(session: ReadSession, identifier: UUID) -> PinnedTargets:
        assert identifier == connector
        return scope

    def strategy[M: Model](kind: TargetKindId, version: UUID, ready: bool, metadata: M) -> BindingStrategy[M]:
        async def read(session: ReadSession, identifier: UUID, pinned: PinnedTargets) -> BindingGroup[M]:
            assert identifier == connector and pinned is scope
            binding = SavedBinding(
                status="available" if ready else "unavailable", version=version, metadata=metadata,
            )
            return BindingGroup(ready, {"shared": binding})

        async def remove(selection: BindingSelection) -> Removal:
            removed.append((kind, selection))
            return Removal.DELETED

        return BindingStrategy(left if kind == left.kind else right, read, remove, f"Remove {kind}")

    first, second = uuid4(), uuid4()
    lookup = strategy(left.kind, first, True, _LookupMetadata(region="east"))
    search = strategy(right.kind, second, False, _SearchMetadata(index="catalog"))
    for invalid in ((lookup,), (lookup, lookup), (lookup, replace(search, key=replace(right)))):
        with pytest.raises(ValueError, match="Incomplete"):
            BindingManagement(catalog_database, inventory, find, *invalid)
    management = BindingManagement[_LookupMetadata | _SearchMetadata](catalog_database, inventory, find, search, lookup)
    report = await management.inspect(connector)
    assert not report.ready and tuple(report.bindings) == targets.references
    saved = report.bindings[TargetRef(right.kind, "shared")]
    assert isinstance(saved, SavedBinding) and saved.metadata == _SearchMetadata(index="catalog")
    selected = BindingSelection(connector, revision, TargetRef(right.kind, "shared"), second)
    assert await management.prepare(replace(selected, version=first)) is Removal.CHANGED
    assert await management.prepare(selected) == "Remove search"
    assert await management.delete(selected) is Removal.DELETED
    assert removed == [(right.kind, selected)]
