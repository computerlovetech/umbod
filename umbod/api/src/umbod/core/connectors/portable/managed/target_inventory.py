from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from ..contracts import PortableManifest
from ..draft_validation.models import ValidatedManifestSnapshot


class TargetDeclaration(Protocol):
    @property
    def target_id(self) -> str: ...

    @property
    def description(self) -> str: ...


@dataclass(frozen=True, slots=True, eq=False)
class InventoryKind[Declaration: TargetDeclaration]:
    kind: TargetKindId
    declaration: type[Declaration]
    project: Callable[[ValidatedManifestSnapshot], TargetGroup[Declaration]]
    matches: Callable[[PortableManifest, TargetGroup[Declaration]], bool]
    matches_candidate: Callable[[PortableManifest, ValidatedManifestSnapshot], bool]

    def group(self, targets: tuple[Declaration, ...], operations_digest: str) -> TargetGroup[Declaration]:
        return TargetGroup(self, targets, operations_digest)


@dataclass(frozen=True, slots=True)
class TargetGroup[Declaration: TargetDeclaration]:
    key: InventoryKind[Declaration]
    declarations: tuple[Declaration, ...]
    operations_digest: str

    def __post_init__(self) -> None:
        if any(type(item) is not self.key.declaration for item in self.declarations):
            raise ValueError("Invalid managed target declaration")
        ordered = tuple(sorted(self.declarations, key=lambda item: item.target_id))
        if len({item.target_id for item in ordered}) != len(ordered):
            raise ValueError("Duplicate managed target")
        object.__setattr__(self, "declarations", ordered)


class TargetEvidence(Protocol):
    @property
    def key(self) -> InventoryKind[Any]: ...

    def restore(self, descriptions: Mapping[str, str]) -> TargetGroup[Any]: ...


@dataclass(frozen=True, slots=True)
class TargetInventory:
    groups: tuple[TargetGroup[Any], ...]

    def __post_init__(self) -> None:
        if len({group.key.kind for group in self.groups}) != len(self.groups):
            raise ValueError("Duplicate managed target kind")
        object.__setattr__(self, "groups", tuple(sorted(self.groups, key=lambda group: group.key.kind)))

    @property
    def references(self) -> tuple[TargetRef, ...]:
        return tuple(TargetRef(group.key.kind, item.target_id) for group in self.groups for item in group.declarations)

    def for_kind[D: TargetDeclaration](self, key: InventoryKind[D]) -> TargetGroup[D]:
        for group in self.groups:
            if group.key is key:
                return group
        raise ValueError("Missing managed target kind")


@dataclass(frozen=True, slots=True)
class InventoryRegistry:
    kinds: tuple[InventoryKind[Any], ...]

    def __post_init__(self) -> None:
        if len({key.kind for key in self.kinds}) != len(self.kinds):
            raise ValueError("Duplicate managed target kind")

    def _complete(self, inventory: TargetInventory) -> bool:
        return {group.key for group in inventory.groups} == set(self.kinds)

    def require_complete(self, inventory: TargetInventory) -> None:
        if not self._complete(inventory):
            raise ValueError("Incomplete managed target inventory")

    def project(self, manifest: ValidatedManifestSnapshot) -> TargetInventory:
        inventory = TargetInventory(tuple(key.project(manifest) for key in self.kinds))
        self.require_complete(inventory)
        return inventory

    def matches(self, manifest: PortableManifest, inventory: TargetInventory) -> bool:
        return self._complete(inventory) and all(
            key.matches(manifest, inventory.for_kind(key)) for key in self.kinds
        )

    def matches_candidate(self, manifest: PortableManifest, expected: ValidatedManifestSnapshot) -> bool:
        return all(key.matches_candidate(manifest, expected) for key in self.kinds)
