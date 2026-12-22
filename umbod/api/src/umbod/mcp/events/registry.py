from typing import Protocol

from umbod.core.callers import CallerSnapshot
from umbod.core.messaging.event_service import EventAccessDenied

from .schemas import Descriptor, PollParams


class EventAdapter(Protocol):
    @property
    def descriptors(self) -> tuple[Descriptor, ...]: ...

    async def eligible_caller(self) -> CallerSnapshot | None: ...

    async def poll(self, caller: CallerSnapshot, params: PollParams) -> dict[str, object]: ...


class EventRegistry:
    def __init__(self, *adapters: EventAdapter) -> None:
        self._adapters = adapters
        self._by_name: dict[str, EventAdapter] = {}
        for adapter in adapters:
            for descriptor in adapter.descriptors:
                if descriptor.name in self._by_name:
                    raise ValueError(f"Duplicate event name: {descriptor.name}")
                self._by_name[descriptor.name] = adapter

    def lookup(self, name: str) -> EventAdapter | None:
        return self._by_name.get(name)

    async def catalogue(self) -> list[dict[str, object]]:
        events = []
        for adapter in self._adapters:
            if await adapter.eligible_caller() is not None:
                events.extend(item.render() for item in adapter.descriptors)
        if not events:
            raise EventAccessDenied()
        return events
