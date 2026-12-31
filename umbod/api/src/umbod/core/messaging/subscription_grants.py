from collections.abc import AsyncIterator
from enum import Enum
from typing import Literal

from pydantic import ConfigDict, JsonValue

from umbod.core.callers.models import CallerSnapshot, SubjectIdentity
from umbod.core.group_grants import (
    Grant,
    GrantAddition,
    GrantResource,
    GroupGrantTarget,
)
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.group_grants.store import (
    DatabaseGrantReader,
    DatabaseGrantStore,
    GrantResourceTooLong,
)
from umbod.core.groups import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.identity_directory.store import SessionObservedUsers
from umbod.core.identity_directory.user_models import UserIdentifier
from umbod.core.identity_directory.users import ObservedUserService
from umbod.core.messaging import grant_boundaries
from umbod.core.messaging.routed_access import NoFeedAccess, verified_event_user
from umbod.core.messaging.routed_events import (
    ChannelFeed,
    ChannelGroupGrant,
    EventDestination,
    EventUser,
    NonblankText,
    RoutedEventReader,
    SharedFeedGrant,
    SharedUserFeed,
    is_event_identity_component,
)
from umbod.core.messaging.stores.subscription_grants import (
    DirectSubscriptionGrant,
    add_direct_grant,
    has_direct_grant,
    revoke_direct_grant,
)
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    ReadSession,
    TransactionMode,
)
from umbod.proxies import Model


class SubscriptionGrant(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    feed: SharedUserFeed
    recipient: UserIdentifier | GroupInstance


class SubscriptionGrantResult(Enum):
    APPLIED = "applied"
    DENIED = "denied"
    RECIPIENT_NOT_FOUND = "recipient_not_found"
    RESOURCE_TOO_LONG = "resource_too_long"


class _SharedFeedResource(GrantResource):
    kind: Literal["shared_user_feed"]
    publisher: EventUser

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {"publisher": self.publisher.model_dump(mode="json")}


class _ChannelResource(GrantResource):
    kind: Literal["channel"]
    channel_id: NonblankText

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {"channel_id": self.channel_id}


_Subscribe = Grant[_SharedFeedResource | _ChannelResource, Literal["subscribe"]]


def _group_grant(
    feed: SharedUserFeed | ChannelFeed, group: GroupInstance
) -> _Subscribe:
    resource = (
        _ChannelResource(kind=feed.kind, channel_id=feed.channel_id)
        if isinstance(feed, ChannelFeed)
        else _SharedFeedResource(kind=feed.kind, publisher=feed.publisher)
    )
    return _Subscribe(
        resource=resource,
        target=GroupGrantTarget(kind="group", instance_id=group.instance_id),
        action="subscribe",
    )


async def _current_groups(
    session: ReadSession, snapshot: CallerSnapshot
) -> frozenset[GroupInstance]:
    groups: set[GroupInstance] = set()
    for group_id in snapshot.groups.group_ids:
        group = await read_group_instance(session, group_id)
        if group is not None:
            groups.add(group)
    return frozenset(groups)


async def _matching_groups(
    session: ReadSession,
    feed: SharedUserFeed | ChannelFeed,
    groups: frozenset[GroupInstance],
) -> AsyncIterator[GroupInstance]:
    grants = DatabaseGrantReader(session, feed.kind, _Subscribe, registry=DEFAULT_TARGET_REGISTRY)
    for group in groups:
        assignment = _group_grant(feed, group)
        if assignment in await grants.list_for_target(assignment.target):
            yield group


async def _shared_sources(
    session: ReadSession,
    feed: SharedUserFeed,
    viewer: EventUser,
    groups: frozenset[GroupInstance],
) -> AsyncIterator[DirectSubscriptionGrant | GroupInstance]:
    direct = DirectSubscriptionGrant.for_users(feed.publisher, viewer)
    if await has_direct_grant(session, direct):
        yield direct
    async for group in _matching_groups(session, feed, groups):
        yield group


async def _shared_grants(
    session: ReadSession,
    feed: SharedUserFeed,
    viewer: EventUser,
    groups: frozenset[GroupInstance],
) -> frozenset[SharedFeedGrant]:
    grants: set[SharedFeedGrant] = set()
    async for source in _shared_sources(session, feed, viewer, groups):
        stream = (
            grant_boundaries.direct_stream(source)
            if isinstance(source, DirectSubscriptionGrant)
            else grant_boundaries.group_stream(feed, source)
        )
        grants.add(
            SharedFeedGrant(
                feed=feed,
                follower=viewer,
                after_position=await grant_boundaries.boundary(session, stream),
            )
        )
    return frozenset(grants)


async def _channel_grants(
    session: ReadSession, channel: ChannelFeed, groups: frozenset[GroupInstance]
) -> frozenset[ChannelGroupGrant]:
    grants: set[ChannelGroupGrant] = set()
    async for group in _matching_groups(session, channel, groups):
        stream = grant_boundaries.group_stream(channel, group)
        grants.add(
            ChannelGroupGrant(
                channel=channel,
                group=group,
                after_position=await grant_boundaries.boundary(session, stream),
            )
        )
    return frozenset(grants)


async def resolve_routed_reader(
    session: ReadSession,
    snapshot: CallerSnapshot,
    destination: EventDestination,
    *,
    through: int,
) -> RoutedEventReader | NoFeedAccess:
    viewer = verified_event_user(snapshot.caller)
    if isinstance(viewer, NoFeedAccess):
        return viewer
    groups = await _current_groups(session, snapshot)
    channels: frozenset[ChannelGroupGrant] = frozenset()
    shared: frozenset[SharedFeedGrant] = frozenset()
    if isinstance(destination, ChannelFeed):
        channels = await _channel_grants(session, destination, groups)
    if isinstance(destination, SharedUserFeed):
        shared = await _shared_grants(session, destination, viewer, groups)
    return RoutedEventReader(
        caller=snapshot.caller,
        authorized_group_instances=groups,
        grant_snapshot_position=through,
        active_channel_grants=channels,
        active_shared_feed_grants=shared,
    )


class ChannelSubscriptionService:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def grant(
        self, channel: ChannelFeed, group: GroupInstance
    ) -> SubscriptionGrantResult:
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            return await _change_group(session, channel, group, add=True)

    async def revoke(
        self, channel: ChannelFeed, group: GroupInstance
    ) -> SubscriptionGrantResult:
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            return await _change_group(session, channel, group, add=False)


class SubscriptionGrantService:
    def __init__(self, database: Database, issuer: str) -> None:
        self._database = database
        self._issuer = issuer

    async def can_subscribe(
        self, snapshot: CallerSnapshot, feed: SharedUserFeed
    ) -> bool:
        viewer = verified_event_user(snapshot.caller)
        if not isinstance(viewer, EventUser):
            return False
        async with self._database.read_session() as session:
            groups = await _current_groups(session, snapshot)
            async for _ in _shared_sources(session, feed, viewer, groups):
                return True
            return False

    async def grant(
        self, snapshot: CallerSnapshot, grant: SubscriptionGrant
    ) -> SubscriptionGrantResult:
        return await self._change(snapshot, grant, add=True)

    async def revoke(
        self, snapshot: CallerSnapshot, grant: SubscriptionGrant
    ) -> SubscriptionGrantResult:
        return await self._change(snapshot, grant, add=False)

    async def _change(
        self, snapshot: CallerSnapshot, grant: SubscriptionGrant, *, add: bool
    ) -> SubscriptionGrantResult:
        publisher = grant.feed.publisher
        if (
            verified_event_user(snapshot.caller) != publisher
            or publisher.issuer != self._issuer
        ):
            return SubscriptionGrantResult.DENIED
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            if isinstance(grant.recipient, GroupInstance):
                return await _change_group(
                    session, grant.feed, grant.recipient, add=add
                )
            users = ObservedUserService(SessionObservedUsers(session), self._issuer)
            identity = await users.resolve(snapshot.caller, grant.recipient)
            if not isinstance(
                identity, SubjectIdentity
            ) or not is_event_identity_component(identity.subject):
                return SubscriptionGrantResult.RECIPIENT_NOT_FOUND
            recipient = EventUser(issuer=self._issuer, subject=identity.subject)
            direct = DirectSubscriptionGrant.for_users(publisher, recipient)
            return await _change_direct(session, direct, add=add)


async def _change_direct(
    session: DatabaseSession, direct: DirectSubscriptionGrant, *, add: bool
) -> SubscriptionGrantResult:
    if not direct.fits_key_limit():
        return SubscriptionGrantResult.RESOURCE_TOO_LONG
    if not add:
        await revoke_direct_grant(session, direct)
    elif not await has_direct_grant(session, direct):
        await add_direct_grant(session, direct)
        await grant_boundaries.activate(session, grant_boundaries.direct_stream(direct))
    return SubscriptionGrantResult.APPLIED


async def _change_group(
    session: DatabaseSession,
    feed: SharedUserFeed | ChannelFeed,
    group: GroupInstance,
    *,
    add: bool,
) -> SubscriptionGrantResult:
    if await read_group_instance(session, group.group_id) != group:
        return SubscriptionGrantResult.RECIPIENT_NOT_FOUND
    grants = DatabaseGrantStore(session, feed.kind, _Subscribe, registry=DEFAULT_TARGET_REGISTRY)
    assignment = _group_grant(feed, group)
    try:
        if not add:
            await grants.revoke(assignment)
            return SubscriptionGrantResult.APPLIED
        if assignment in await grants.list_for_target(assignment.target):
            return SubscriptionGrantResult.APPLIED
        if await grants.add(assignment) is GrantAddition.TARGET_NOT_FOUND:
            return SubscriptionGrantResult.RECIPIENT_NOT_FOUND
    except GrantResourceTooLong:
        return SubscriptionGrantResult.RESOURCE_TOO_LONG
    await grant_boundaries.activate(session, grant_boundaries.group_stream(feed, group))
    return SubscriptionGrantResult.APPLIED
