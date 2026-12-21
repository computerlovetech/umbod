from typing import Protocol

from .models import Fresh, Mechanism, Recovered


class EligibilityProbes(Protocol):
    def form_confirmation(self) -> bool: ...

    def embedded_review(self) -> bool: ...

    def browser_review(self) -> bool: ...


class InteractionLifecycle[T](Protocol):
    async def recover(self) -> Recovered[T] | Fresh: ...

    async def start(self, mechanism: Mechanism) -> T: ...
