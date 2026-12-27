from typing import Protocol


class IdentifiedTarget(Protocol):
    @property
    def target_id(self) -> str: ...


class ProposedTarget(IdentifiedTarget, Protocol):
    @property
    def action(self) -> str: ...


class PendingBinding(ProposedTarget, Protocol):
    @property
    def generation(self) -> str: ...


class BindingUnavailable(Exception):
    pass
