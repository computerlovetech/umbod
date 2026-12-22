from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.umbod.infrastructure.persistence.postgresql.support import (
    postgresql_namespace,
)
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    CallerSnapshot,
    DeclaredIssuer,
    GroupMembership,
    SubjectIdentity,
)
from umbod.core.messaging import (
    ChannelFeed,
    DatabaseRoutedEventStream,
    PublishRoutedEvent,
    RoutedEvent,
    SystemEventOrigin,
)
from umbod.core.messaging.event_service import (
    EventAccessDenied,
    EventPage,
    EventService,
)
from umbod.core.messaging.routed_provider import (
    RoutedDelivery,
    RoutedEventProvider,
    RoutedKind,
    RoutedSubscription,
)
from umbod.core.messaging.subscription_grants import ChannelSubscriptionService
from umbod.core.persistence import Database
from umbod.infrastructure.persistence.postgresql import open_postgresql_database
from umbod.infrastructure.persistence.postgresql.schema_preparation import (
    migrate_postgresql_schema,
)

pytestmark = pytest.mark.asyncio

_KEY = "replica-key"
_CHANNEL = ChannelFeed(channel_id="alerts")
_MESSAGES = RoutedSubscription(RoutedKind.CHANNEL, _CHANNEL.channel_id)
_MEMBER = CallerSnapshot(
    caller=CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(
            issuer=DeclaredIssuer(value="issuer"), subject="member"
        ),
    ),
    groups=GroupMembership(group_ids=("team",)),
)


async def _poll(
    database: Database, cursor: str | None = None
) -> EventPage[RoutedDelivery]:
    return await EventService(database, _KEY).poll(
        RoutedEventProvider(_KEY), _MEMBER, _MESSAGES, cursor=cursor
    )


async def _assert_snapshot(writer: Database, replica: Database) -> None:
    group = await register_group_instance(writer, "team")
    grants = ChannelSubscriptionService(writer)
    await grants.grant(_CHANNEL, group)
    start = await _poll(writer)
    publisher = DatabaseRoutedEventStream(writer)
    publication = PublishRoutedEvent(
        event=RoutedEvent(
            event_type="alert",
            occurred_at=datetime.now(UTC),
            origin=SystemEventOrigin(source="monitor"),
            payload={},
        ),
        destinations=frozenset({_CHANNEL}),
    )
    first = await publisher.publish(publication)
    second = await publisher.publish(publication)
    original = await _poll(writer, start.cursor)
    retry = await _poll(replica, start.cursor)
    assert retry.changes == original.changes
    assert retry.cursor != original.cursor
    assert len({event.event_id for event in retry.changes}) == 2
    async with replica.read_session() as session:
        provider = RoutedEventProvider(_KEY)
        stream = await provider.open(session, _MEMBER, _MESSAGES)
        (row,) = await stream.read(after=0, through=stream.watermark, limit=1)
        assert row.sequence == first.position
        await grants.revoke(_CHANNEL, group)
        late = await publisher.publish(publication)
        (remaining,) = await stream.read(
            after=row.sequence, through=late.position, limit=2
        )
        assert remaining.sequence == second.position
        same_snapshot = await provider.open(session, _MEMBER, _MESSAGES)
        assert same_snapshot.watermark == second.position
    with pytest.raises(EventAccessDenied):
        await _poll(replica, start.cursor)
    await grants.grant(_CHANNEL, group)
    clipped = await _poll(replica, start.cursor)
    assert not clipped.changes and not clipped.truncated and not clipped.has_more
    await publisher.publish(publication)
    (latest,) = (await _poll(replica, start.cursor)).changes
    assert latest not in original.changes


async def test_sqlite_channel_snapshot_under_concurrent_writes(tmp_path: Path) -> None:
    path = tmp_path / "routed.sqlite"
    async with AsyncExitStack() as stack:
        writer = await prepared_sqlite_runtime(path)
        stack.push_async_callback(writer.shutdown)
        replica = await prepared_sqlite_runtime(path)
        stack.push_async_callback(replica.shutdown)
        await _assert_snapshot(writer.database, replica.database)


async def test_postgresql_channel_snapshot_under_concurrent_writes() -> None:
    async with postgresql_namespace() as namespace:
        async with (
            open_postgresql_database(namespace.dsn, schema=namespace.schema) as writer,
            namespace.open_database() as replica,
        ):
            await migrate_postgresql_schema(writer, namespace.schema)
            await _assert_snapshot(writer, replica)
