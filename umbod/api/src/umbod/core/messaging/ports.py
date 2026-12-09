from typing import Protocol

from umbod.core.messaging.routed_events import (
    PublishRoutedEvent,
    ReadRoutedEvents,
    RoutedEventOccurrence,
    RoutedEventReader,
    RoutedEventReadResult,
)


class RoutedEventStream(Protocol):
    async def current_position(self) -> int: ...

    async def publish(self, command: PublishRoutedEvent) -> RoutedEventOccurrence: ...

    async def read(
        self, reader: RoutedEventReader, request: ReadRoutedEvents
    ) -> RoutedEventReadResult: ...
