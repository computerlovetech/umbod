from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from .target_inventory import TargetDeclaration


type BindingAction = Literal["retain", "configure", "remove"]


@dataclass(frozen=True, slots=True)
class BindingChange[Declaration: TargetDeclaration]:
    ref: TargetRef
    declaration: Declaration
    action: BindingAction


@dataclass(frozen=True, slots=True)
class BindingPlan[Declaration: TargetDeclaration, Replacement]:
    changes: tuple[BindingChange[Declaration], ...]
    validate: Callable[[Declaration, Replacement], bool] = field(repr=False)

    def accepts(self, replacements: Mapping[str, Replacement]) -> bool:
        required = {item.ref.target_id: item.declaration for item in self.changes if item.action == "configure"}
        return required.keys() == replacements.keys() and all(
            self.validate(target, replacements[key]) for key, target in required.items()
        )

    @property
    def retained(self) -> frozenset[str]:
        return frozenset(item.ref.target_id for item in self.changes if item.action == "retain")


@dataclass(frozen=True, slots=True)
class TargetRevisionPolicy[Declaration: TargetDeclaration, Binding, Replacement]:
    kind: TargetKindId
    can_retain: Callable[[Declaration, Declaration, Binding], bool]
    validate: Callable[[Declaration, Replacement], bool]

    def plan(
        self, baseline: Sequence[Declaration], candidate: Sequence[Declaration], configured: Mapping[str, Binding],
    ) -> BindingPlan[Declaration, Replacement]:
        before = {item.target_id: item for item in baseline}
        after = {item.target_id: item for item in candidate}
        changes: list[BindingChange[Declaration]] = []
        for key, declaration in sorted((before | after).items()):
            action: BindingAction = "configure"
            if key not in after:
                action = "remove"
            elif key in before and key in configured and self.can_retain(before[key], declaration, configured[key]):
                action = "retain"
            changes.append(BindingChange(TargetRef(self.kind, key), declaration, action))
        return BindingPlan(tuple(changes), self.validate)
