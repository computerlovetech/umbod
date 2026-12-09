from typing import Annotated, Protocol

from pydantic import ConfigDict, Field

from umbod.core.callers.models import CallerContext
from umbod.core.groups.models import GroupInstance
from umbod.core.messaging.routed_events import (
    ChannelGroupGrant,
    EventDestination,
    RoutedEvent,
    RoutedEventReadDenied,
    SharedFeedGrant,
)
from umbod.proxies import Model


class RouteEvent(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event: RoutedEvent
    requested_destinations: frozenset[EventDestination]


class RouteToDestinations(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    destinations: Annotated[frozenset[EventDestination], Field(min_length=1)]


class EventPublicationSkipped(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)


EventRoutingDecision = RouteToDestinations | EventPublicationSkipped


class EventRoutingPolicy(Protocol):
    async def resolve_destinations(
        self, request: RouteEvent
    ) -> EventRoutingDecision: ...


class EventFeedGrants(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_instances: frozenset[GroupInstance]
    channel_grants: frozenset[ChannelGroupGrant]
    shared_feed_grants: frozenset[SharedFeedGrant]


class EventFeedReadPolicy(Protocol):
    async def resolve_grants(
        self, caller: CallerContext, destination: EventDestination
    ) -> EventFeedGrants | RoutedEventReadDenied: ...
