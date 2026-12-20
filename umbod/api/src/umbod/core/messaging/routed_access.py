from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import assert_never

from umbod.core.callers.models import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.core.groups.models import GroupInstance
from umbod.core.messaging.routed_events import (
    ChannelFeed,
    EventDestination,
    EventUser,
    PrivateInbox,
    RoutedEventReader,
    SharedUserFeed,
    is_event_identity_component,
)


@dataclass(frozen=True)
class ReadFromPosition:
    after_position: int


@dataclass(frozen=True)
class NoFeedAccess:
    pass


FeedAccess = ReadFromPosition | NoFeedAccess


def verified_event_user(caller: CallerContext) -> EventUser | NoFeedAccess:
    identity = caller.subject
    if caller.authentication != AuthenticationProvenance.UPSTREAM_VERIFIED:
        return NoFeedAccess()
    if not isinstance(identity, SubjectIdentity) or not isinstance(
        identity.issuer, DeclaredIssuer
    ):
        return NoFeedAccess()
    if not all(
        map(is_event_identity_component, (identity.issuer.value, identity.subject))
    ):
        return NoFeedAccess()
    return EventUser(issuer=identity.issuer.value, subject=identity.subject)


def _earliest_access(positions: list[int]) -> FeedAccess:
    return ReadFromPosition(min(positions)) if positions else NoFeedAccess()


async def _channel_access(
    reader: RoutedEventReader,
    channel: ChannelFeed,
    is_current_group: Callable[[GroupInstance], Awaitable[bool]],
) -> FeedAccess:
    positions = [
        grant.after_position
        for grant in reader.active_channel_grants
        if grant.channel == channel
        and grant.group in reader.authorized_group_instances
        and await is_current_group(grant.group)
    ]
    return _earliest_access(positions)


async def resolve_feed_access(
    reader: RoutedEventReader,
    destination: EventDestination,
    is_current_group: Callable[[GroupInstance], Awaitable[bool]],
) -> FeedAccess:
    viewer = verified_event_user(reader.caller)
    if isinstance(viewer, NoFeedAccess):
        return viewer
    match destination:
        case PrivateInbox(user=user):
            return ReadFromPosition(0) if user == viewer else NoFeedAccess()
        case ChannelFeed():
            return await _channel_access(reader, destination, is_current_group)
        case SharedUserFeed():
            return _earliest_access(
                [
                    grant.after_position
                    for grant in reader.active_shared_feed_grants
                    if grant.feed == destination and grant.follower == viewer
                ]
            )
        case _:
            assert_never(destination)
