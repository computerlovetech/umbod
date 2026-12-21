from typing import Protocol

from .models import Fresh, Mechanism, Recovered


class InteractionLifecycle[T](Protocol):
    async def recover(self) -> Recovered[T] | Fresh: ...

    async def start(self, mechanism: Mechanism) -> T: ...
