from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from umbod.proxies import Model

from ..managed.target_inventory import InventoryKind, InventoryRegistry
from .ports import IdentifiedTarget


class TargetInterface(Protocol):
    @property
    def key(self) -> InventoryKind[Any]: ...

    @property
    def review(self) -> type[IdentifiedTarget]: ...

    @property
    def field(self) -> str: ...


@dataclass(frozen=True, slots=True)
class TargetInterfaces[Adapter: TargetInterface]:
    inventory: InventoryRegistry
    entries: tuple[Adapter, ...]

    def __post_init__(self) -> None:
        count = len(self.entries)
        keys = {entry.key for entry in self.entries}
        if len(keys) != count or keys != set(self.inventory.kinds):
            raise ValueError("Incomplete target interface registration")
        if len({entry.review for entry in self.entries}) != count or len({entry.field for entry in self.entries}) != count:
            raise ValueError("Ambiguous target interface registration")

    def project[T: Model](self, contract: type[T], render: Callable[[Adapter], Model]) -> T:
        fields: dict[str, object] = {}
        for entry in self.entries:
            part = render(entry)
            for name in type(part).model_fields:
                if name in fields or name not in contract.model_fields:
                    raise ValueError("Invalid target projection")
                fields[name] = getattr(part, name)
        if fields.keys() != contract.model_fields.keys():
            raise ValueError("Incomplete target projection")
        return contract.model_validate(fields)

    def reviews[R: IdentifiedTarget](self, targets: tuple[R, ...]) -> dict[str, tuple[R, ...]]:
        groups: dict[str, list[R]] = {entry.field: [] for entry in self.entries}
        fields = {entry.review: entry.field for entry in self.entries}
        for target in targets:
            name = fields.get(type(target))
            if name is None:
                raise ValueError("Unsupported target review")
            groups[name].append(target)
        return {name: tuple(items) for name, items in groups.items()}
