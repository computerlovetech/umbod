from umbod.core.callers.models import CallerContext
from umbod.core.messaging.ports import RoutedEventStream
from umbod.core.messaging.routed_events import (
    PublishRoutedEvent,
    ReadRoutedEvents,
    RoutedEventOccurrence,
    RoutedEventReadDenied,
    RoutedEventReader,
    RoutedEventReadResult,
)
from umbod.core.messaging.routing_policy import (
    EventFeedReadPolicy,
    EventPublicationSkipped,
    EventRoutingPolicy,
    RouteEvent,
)


class EventRouter:
    def __init__(
        self,
        stream: RoutedEventStream,
        routing: EventRoutingPolicy,
        access: EventFeedReadPolicy,
    ) -> None:
        self._stream = stream
        self._routing = routing
        self._access = access

    async def publish(
        self, request: RouteEvent
    ) -> RoutedEventOccurrence | EventPublicationSkipped:
        decision = await self._routing.resolve_destinations(request)
        if isinstance(decision, EventPublicationSkipped):
            return decision
        return await self._stream.publish(
            PublishRoutedEvent(event=request.event, destinations=decision.destinations)
        )

    async def read(
        self, caller: CallerContext, request: ReadRoutedEvents
    ) -> RoutedEventReadResult:
        position = await self._stream.current_position()
        grants = await self._access.resolve_grants(caller, request.destination)
        if isinstance(grants, RoutedEventReadDenied):
            return grants
        reader = RoutedEventReader(
            caller=caller,
            authorized_group_instances=grants.group_instances,
            grant_snapshot_position=position,
            active_channel_grants=grants.channel_grants,
            active_shared_feed_grants=grants.shared_feed_grants,
        )
        return await self._stream.read(reader, request)
