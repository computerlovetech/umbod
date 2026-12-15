from umbod.core.callers.models import CallerContext
from umbod.core.messaging.routed_events import (
    EventDestination,
    PrivateInbox,
    RoutedEventReadDenied,
)
from umbod.core.messaging.routing_policy import (
    EventFeedGrants,
    EventPublicationSkipped,
    EventRoutingDecision,
    RouteEvent,
    RouteToDestinations,
)


class ExplicitDestinationsPolicy:
    async def resolve_destinations(self, request: RouteEvent) -> EventRoutingDecision:
        if not request.requested_destinations:
            return EventPublicationSkipped()
        return RouteToDestinations(destinations=request.requested_destinations)


class PrivateInboxOnlyPolicy:
    async def resolve_grants(
        self, caller: CallerContext, destination: EventDestination
    ) -> EventFeedGrants | RoutedEventReadDenied:
        del caller
        if not isinstance(destination, PrivateInbox):
            return RoutedEventReadDenied()
        return EventFeedGrants(
            group_instances=frozenset(),
            channel_grants=frozenset(),
            shared_feed_grants=frozenset(),
        )
