from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.support.groups import delete_group
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    CallerSnapshot,
    DeclaredIssuer,
    GroupMembership,
    SubjectIdentity,
)
from umbod.core.filesystem.stores.events import high_watermark
from umbod.core.groups import GroupDeleted, GroupInUse
from umbod.core.identity_directory.models import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.identity_directory.user_models import SubjectUsersLookup
from umbod.core.messaging import (
    ChannelFeed,
    DatabaseRoutedEventStream,
    EventDestination,
    EventUser,
    PublishRoutedEvent,
    ReadRoutedEvents,
    RoutedEvent,
    RoutedEventOccurrence,
    RoutedEventPage,
    RoutedEventReader,
    RoutedEventReadDenied,
    RoutedEventReadResult,
    SharedUserFeed,
    SubscriptionGrant,
    SubscriptionGrantResult,
    SubscriptionGrantService,
    UserEventOrigin,
    grant_boundaries,
    journal,
)
from umbod.core.messaging.stores.subscription_grants import (
    DirectSubscriptionGrant,
    add_direct_grant,
)
from umbod.core.messaging.subscription_grants import (
    ChannelSubscriptionService,
    resolve_routed_reader,
)
from umbod.core.persistence import Database, TransactionMode

pytestmark = pytest.mark.asyncio

_CHANNEL = ChannelFeed(channel_id="Team/速報 ")
_FEED = SharedUserFeed(publisher=EventUser(issuer="issuer", subject="publisher"))
_VIEWER = EventUser(issuer="issuer", subject="viewer")


def _caller(user: EventUser, *groups: str) -> CallerSnapshot:
    return CallerSnapshot(
        caller=CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(
                issuer=DeclaredIssuer(value=user.issuer), subject=user.subject
            ),
        ),
        groups=GroupMembership(group_ids=groups),
    )


_OWNER = _caller(_FEED.publisher)
_MEMBER = _caller(_VIEWER, "team", "unregistered")


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture
async def direct(database: Database) -> SubscriptionGrant:
    directory = DatabaseIdentityDirectory(database)
    await directory.observe(
        IdentityObservation(
            issuer=_VIEWER.issuer,
            subject=_VIEWER.subject,
            claim="groups",
            groups=("team",),
            name="viewer",
            email="",
            email_verification="unknown",
            observed_at=datetime.now(UTC),
        )
    )
    (user,) = await directory.find_subject_users(
        SubjectUsersLookup(issuer=_VIEWER.issuer, subjects=frozenset({_VIEWER.subject}))
    )
    return SubscriptionGrant(feed=_FEED, recipient=user.user_id)


async def _publish(database: Database) -> RoutedEventOccurrence:
    return await DatabaseRoutedEventStream(database).publish(
        PublishRoutedEvent(
            event=RoutedEvent(
                event_type="message",
                occurred_at=datetime(2000, 1, 1, tzinfo=UTC),
                origin=UserEventOrigin(user=_FEED.publisher),
                payload={},
            ),
            destinations=frozenset({_CHANNEL, _FEED}),
        )
    )


async def _reader(
    database: Database, feed: EventDestination, snapshot: CallerSnapshot = _MEMBER
) -> RoutedEventReader:
    async with database.read_session() as session:
        through = await journal.current_position(session, stream="routed")
        reader = await resolve_routed_reader(session, snapshot, feed, through=through)
    if not isinstance(reader, RoutedEventReader):
        raise ValueError("Expected verified caller")
    return reader


async def _read(database: Database, feed: EventDestination) -> RoutedEventReadResult:
    return await DatabaseRoutedEventStream(database).read(
        await _reader(database, feed),
        ReadRoutedEvents(destination=feed, after_position=0, limit=10),
    )


async def test_channel_grant_only_admits_exact_current_membership_and_channel(
    database: Database,
) -> None:
    service = ChannelSubscriptionService(database)
    group = await register_group_instance(database, "team")
    assert await _read(database, _CHANNEL) == RoutedEventReadDenied()
    assert await service.grant(_CHANNEL, group) == SubscriptionGrantResult.APPLIED
    reader = await _reader(database, _CHANNEL)
    assert reader.authorized_group_instances == {group}
    (grant,) = reader.active_channel_grants
    assert grant.group == group
    assert grant.after_position > reader.grant_snapshot_position == 0
    assert not (
        await _reader(database, _CHANNEL, _caller(_VIEWER))
    ).active_channel_grants
    assert (
        await _read(database, ChannelFeed(channel_id=_CHANNEL.channel_id.strip()))
        == RoutedEventReadDenied()
    )
    async with database.read_session() as session:
        assert await high_watermark(session) == 0


async def test_channel_grant_cannot_be_applied_to_recreated_group(
    database: Database,
) -> None:
    service = ChannelSubscriptionService(database)
    group = await register_group_instance(database, "team")
    await service.grant(_CHANNEL, group)
    assert await delete_group(database, "team") == GroupInUse()
    assert await service.revoke(_CHANNEL, group) == SubscriptionGrantResult.APPLIED
    assert await delete_group(database, "team") == GroupDeleted()
    replacement = await register_group_instance(database, "team")
    assert replacement != group
    assert (
        await service.grant(_CHANNEL, group)
        == SubscriptionGrantResult.RECIPIENT_NOT_FOUND
    )
    assert await _read(database, _CHANNEL) == RoutedEventReadDenied()
    async with database.read_session() as session:
        assert (
            await grant_boundaries.boundary(
                session, grant_boundaries.group_stream(_CHANNEL, replacement)
            )
            == 0
        )


async def test_shared_sources_only_admit_history_since_earliest_live_grant(
    database: Database, direct: SubscriptionGrant
) -> None:
    service = SubscriptionGrantService(database, _VIEWER.issuer)
    group = await register_group_instance(database, "team")
    team = SubscriptionGrant(feed=_FEED, recipient=group)
    await _publish(database)
    await service.grant(_OWNER, direct)
    first = await _publish(database)
    await service.grant(_OWNER, team)
    second = await _publish(database)
    for assignment in (direct, team):
        await service.grant(_OWNER, assignment)
    assert await _read(database, _FEED) == RoutedEventPage(events=(first, second))
    await service.revoke(_OWNER, direct)
    assert await _read(database, _FEED) == RoutedEventPage(events=(second,))
    await service.revoke(_OWNER, team)
    assert await _read(database, _FEED) == RoutedEventReadDenied()
    revoked = await _publish(database)
    await service.grant(_OWNER, direct)
    reader = await _reader(database, _FEED)
    (grant,) = reader.active_shared_feed_grants
    assert grant.after_position > revoked.position == reader.grant_snapshot_position
    assert await _read(database, _FEED) == RoutedEventPage(events=())
    restored = await _publish(database)
    assert await _read(database, _FEED) == RoutedEventPage(events=(restored,))


async def test_existing_assignment_without_marker_keeps_zero_bound(
    database: Database, direct: SubscriptionGrant
) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await add_direct_grant(
            session, DirectSubscriptionGrant.for_users(_FEED.publisher, _VIEWER)
        )
    await SubscriptionGrantService(database, _VIEWER.issuer).grant(_OWNER, direct)
    (grant,) = (await _reader(database, _FEED)).active_shared_feed_grants
    assert grant.after_position == 0


async def test_distinct_issuer_subject_pairs_do_not_share_a_marker(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    streams: set[str] = set()
    for issuer, subject in (("a:b", "c"), ("a", "b:c")):
        feed = SharedUserFeed(publisher=EventUser(issuer=issuer, subject=subject))
        service = SubscriptionGrantService(database, issuer)
        await service.grant(
            _caller(feed.publisher), SubscriptionGrant(feed=feed, recipient=group)
        )
        streams.add(grant_boundaries.group_stream(feed, group))
    assert len(streams) == 2
    async with database.read_session() as session:
        for stream in streams:
            position = await journal.current_position(session, stream=stream)
            assert await journal.read(
                session,
                stream=stream,
                topic="activation",
                after=0,
                through=position,
                limit=2,
            ) == (journal.JournalEntry(position, "{}"),)


async def test_duplicate_channel_grant_preserves_history_until_reactivation(
    database: Database,
) -> None:
    service = ChannelSubscriptionService(database)
    group = await register_group_instance(database, "team")
    await service.grant(_CHANNEL, group)
    event = await _publish(database)
    await service.grant(_CHANNEL, group)
    assert await _read(database, _CHANNEL) == RoutedEventPage(events=(event,))
    for _ in range(2):
        await service.revoke(_CHANNEL, group)
    assert await _read(database, _CHANNEL) == RoutedEventReadDenied()
    await _publish(database)
    await service.grant(_CHANNEL, group)
    restored = await _publish(database)
    assert await _read(database, _CHANNEL) == RoutedEventPage(events=(restored,))
