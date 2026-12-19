from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, NewType

from umbod_sdk.connectors.declaration import target_fields


TargetKindId = NewType("TargetKindId", str)


@dataclass(frozen=True, slots=True)
class TargetRef:
    kind: TargetKindId
    target_id: str


@dataclass(frozen=True, slots=True)
class TargetDeclarations[Entry]:
    kind: TargetKindId
    targets_field: str
    operations_field: str
    required: bool
    normalize: Callable[[object], dict[str, Entry]]
    validate_operations: Callable[[object, Mapping[str, Entry]], None]

    def validate(self, manifest: dict[str, Any]) -> None:
        if not self.required and self.targets_field not in manifest and self.operations_field not in manifest:
            return
        targets = self.normalize(manifest.get(self.targets_field))
        if self.operations_field in manifest:
            self.validate_operations(manifest[self.operations_field], targets)
        manifest[self.targets_field] = targets


@dataclass(frozen=True, slots=True)
class TargetDeclarationRegistry:
    declarations: tuple[TargetDeclarations[Any], ...]
    fields: frozenset[str] = field(init=False)

    def __post_init__(self) -> None:
        entries = tuple((item.kind, item.targets_field, item.operations_field) for item in self.declarations)
        object.__setattr__(self, "fields", frozenset(target_fields(entries)))

    def validate(self, manifest: dict[str, Any]) -> None:
        for declaration in self.declarations:
            declaration.validate(manifest)
