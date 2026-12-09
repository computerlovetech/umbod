from collections.abc import AsyncIterator
from datetime import datetime, timezone

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.callers.models import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.core.messaging import (
    ChannelFeed,
    DatabaseRoutedEventStream,
    EventDestination,
    EventFeedGrants,
    EventPublicationSkipped,
    EventRouter,
    EventRoutingDecision,
    ExplicitDestinationsPolicy,
    PrivateInbox,
    PrivateInboxOnlyPolicy,
    ReadRoutedEvents,
    RouteEvent,
    RouteToDestinations,
    RoutedEvent,
    RoutedEventOccurrence,
    RoutedEventPage,
    RoutedEventReadDenied,
    RoutedEventStream,
    SharedFeedGrant,
    SharedUserFeed,
    EventUser,
    UserEventOrigin,
)

_ALICE = EventUser(issuer="issuer", subject="alice")
_BOB = EventUser(issuer="issuer", subject="bob")
_INBOX = PrivateInbox(user=_ALICE)
_SHARED = SharedUserFeed(publisher=_ALICE)
_CHANNEL = ChannelFeed(channel_id="ops")


@pytest_asyncio.fixture
async def stream() -> AsyncIterator[RoutedEventStream]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield DatabaseRoutedEventStream(runtime.database)
    finally:
        await runtime.shutdown()


def _caller(user: EventUser, authentication: AuthenticationProvenance) -> CallerContext:
    return CallerContext(
        authentication=authentication,
        subject=SubjectIdentity(
            issuer=DeclaredIssuer(value=user.issuer), subject=user.subject
        ),
    )


def _verified(user: EventUser) -> CallerContext:
    return _caller(user, AuthenticationProvenance.UPSTREAM_VERIFIED)


def _publication(*destinations: EventDestination) -> RouteEvent:
    return RouteEvent(
        event=RoutedEvent(
            event_type="tool.completed",
            occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            origin=UserEventOrigin(user=_ALICE),
            payload={},
        ),
        requested_destinations=frozenset(destinations),
    )


def _read(destination: EventDestination) -> ReadRoutedEvents:
    return ReadRoutedEvents(destination=destination, after_position=0, limit=10)


class _SelectPrivateInbox:
    async def resolve_destinations(self, request: RouteEvent) -> EventRoutingDecision:
        return RouteToDestinations(destinations=frozenset({_INBOX}))


class _SkipPublication:
    async def resolve_destinations(self, request: RouteEvent) -> EventRoutingDecision:
        return EventPublicationSkipped()


class _FollowerPolicy:
    def __init__(self) -> None:
        self._active = True

    def revoke(self) -> None:
        self._active = False

    async def resolve_grants(
        self, caller: CallerContext, destination: EventDestination
    ) -> EventFeedGrants | RoutedEventReadDenied:
        if not self._active or caller != _verified(_BOB) or destination != _SHARED:
            return RoutedEventReadDenied()
        return EventFeedGrants(
            group_instances=frozenset(),
            channel_grants=frozenset(),
            shared_feed_grants=frozenset(
                {SharedFeedGrant(feed=_SHARED, follower=_BOB, after_position=0)}
            ),
        )


class _PublishDuringAccessPolicy(_FollowerPolicy):
    def __init__(self, publisher: EventRouter) -> None:
        super().__init__()
        self._publisher = publisher

    async def resolve_grants(
        self, caller: CallerContext, destination: EventDestination
    ) -> EventFeedGrants | RoutedEventReadDenied:
        await self._publisher.publish(_publication(_SHARED))
        return await super().resolve_grants(caller, destination)


@pytest.mark.asyncio
async def test_explicit_routing_delivers_to_an_addressed_private_inbox(
    stream: RoutedEventStream,
) -> None:
    router = EventRouter(stream, ExplicitDestinationsPolicy(), PrivateInboxOnlyPolicy())
    event = await router.publish(_publication(_INBOX))

    assert isinstance(event, RoutedEventOccurrence)
    assert await router.read(_verified(_ALICE), _read(_INBOX)) == RoutedEventPage(
        events=(event,)
    )


@pytest.mark.asyncio
async def test_empty_explicit_destinations_do_not_append_an_event(
    stream: RoutedEventStream,
) -> None:
    router = EventRouter(stream, ExplicitDestinationsPolicy(), PrivateInboxOnlyPolicy())

    assert await router.publish(_publication()) == EventPublicationSkipped()
    assert await stream.current_position() == 0


@pytest.mark.asyncio
async def test_routing_policy_can_decline_a_preaddressed_publication(
    stream: RoutedEventStream,
) -> None:
    router = EventRouter(stream, _SkipPublication(), PrivateInboxOnlyPolicy())

    assert await router.publish(_publication(_INBOX)) == EventPublicationSkipped()
    assert await stream.current_position() == 0


@pytest.mark.asyncio
async def test_injected_policy_can_route_an_unaddressed_event(
    stream: RoutedEventStream,
) -> None:
    router = EventRouter(stream, _SelectPrivateInbox(), PrivateInboxOnlyPolicy())
    event = await router.publish(_publication())

    assert isinstance(event, RoutedEventOccurrence)
    assert await router.read(_verified(_ALICE), _read(_INBOX)) == RoutedEventPage(
        events=(event,)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "destination"),
    [
        (_verified(_BOB), _INBOX),
        (_verified(EventUser(issuer="other issuer", subject="alice")), _INBOX),
        (_verified(EventUser(issuer="issuer", subject="Alice")), _INBOX),
        (_caller(_ALICE, AuthenticationProvenance.LOCAL_TEST), _INBOX),
        (_verified(_ALICE), _SHARED),
        (_verified(_ALICE), _CHANNEL),
    ],
)
async def test_private_inbox_policy_preserves_verified_owner_boundary(
    stream: RoutedEventStream, caller: CallerContext, destination: EventDestination
) -> None:
    router = EventRouter(stream, ExplicitDestinationsPolicy(), PrivateInboxOnlyPolicy())
    await router.publish(_publication(_INBOX, _SHARED, _CHANNEL))

    assert await router.read(caller, _read(destination)) == RoutedEventReadDenied()


@pytest.mark.asyncio
async def test_revoked_read_grant_is_not_reused_on_next_read(
    stream: RoutedEventStream,
) -> None:
    access = _FollowerPolicy()
    router = EventRouter(stream, ExplicitDestinationsPolicy(), access)
    event = await router.publish(_publication(_SHARED))
    assert isinstance(event, RoutedEventOccurrence)
    assert await router.read(_verified(_BOB), _read(_SHARED)) == RoutedEventPage(
        events=(event,)
    )

    access.revoke()

    assert await router.read(_verified(_BOB), _read(_SHARED)) == RoutedEventReadDenied()


@pytest.mark.asyncio
async def test_read_excludes_events_published_while_grants_are_loaded(
    stream: RoutedEventStream,
) -> None:
    publisher = EventRouter(
        stream, ExplicitDestinationsPolicy(), PrivateInboxOnlyPolicy()
    )
    router = EventRouter(
        stream, ExplicitDestinationsPolicy(), _PublishDuringAccessPolicy(publisher)
    )
    first = await publisher.publish(_publication(_SHARED))
    assert isinstance(first, RoutedEventOccurrence)

    assert await router.read(_verified(_BOB), _read(_SHARED)) == RoutedEventPage(
        events=(first,)
    )
    assert await stream.current_position() > first.position
