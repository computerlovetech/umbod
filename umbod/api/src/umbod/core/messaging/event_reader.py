from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, Unpack

from umbod.core.callers import CallerSnapshot
from umbod.proxies import Model

from .event_service import EventPage, EventProvider, EventService, ReplayOptions


@dataclass(frozen=True)
class EventOccurrence:
    event_id: str
    occurred_at: datetime
    data: Model


@dataclass(frozen=True)
class EventDefinition[Q, T]:
    name: str
    description: str
    arguments: type[Model]
    payload: type[Model]
    criteria: Callable[[Model], Q]
    project: Callable[[T], EventOccurrence]


class EventReader[Q, T](Protocol):
    async def read(
        self, caller: CallerSnapshot, definition: EventDefinition[Q, T], arguments: Model, **options: Unpack[ReplayOptions],
    ) -> EventPage[EventOccurrence]: ...


@dataclass(frozen=True)
class JournalReader[Q, T]:
    service: EventService
    provider: EventProvider[Q, T]

    async def read(
        self, caller: CallerSnapshot, definition: EventDefinition[Q, T], arguments: Model, **options: Unpack[ReplayOptions],
    ) -> EventPage[EventOccurrence]:
        if type(arguments) is not definition.arguments:
            raise ValueError("Invalid event arguments")
        request = definition.criteria(arguments)
        page = await self.service.poll(self.provider, caller, request, **options)
        return EventPage(
            changes=tuple(definition.project(change) for change in page.changes),
            cursor=page.cursor,
            truncated=page.truncated,
            has_more=page.has_more,
        )
