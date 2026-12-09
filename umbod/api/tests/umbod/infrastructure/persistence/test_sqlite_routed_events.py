from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

import pytest

from messaging.models import MessagingEvent
from tests.persistence_runtime import prepared_sqlite_runtime
from umbod.core.callers.models import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.core.messaging import (
    CHECKPOINT_TABLE,
    EVENT_TABLE,
    ChannelFeed,
    DatabaseEventCheckpointStore,
    DatabaseEventStream,
    DatabaseRoutedEventStream,
    EventUser,
    PrivateInbox,
    PublishRoutedEvent,
    ReadRoutedEvents,
    RoutedEvent,
    RoutedEventPage,
    RoutedEventReader,
    UserEventOrigin,
)
from umbod.core.messaging.stores.routed_schema import (
    DELIVERY_POSITION,
    DELIVERY_TABLE,
    OCCURRENCE_POSITION,
    OCCURRENCE_TABLE,
)
from umbod.core.persistence import DeleteQuery, Equals, TransactionMode
from umbod.infrastructure.persistence.sqlite.factories import (
    create_unpooled_sqlite_database,
)


@pytest.mark.asyncio
async def test_sqlite_routed_feeds_preserve_existing_runtime_stream_and_survive_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "messaging.sqlite3"
    user = EventUser(issuer="issuer", subject="owner")
    runtime_event = MessagingEvent(
        event_type="connector.configuration.changed", subject="connector"
    )
    old = create_unpooled_sqlite_database(str(path), create_parent_dirs=False)
    await old.ensure_schema((EVENT_TABLE, CHECKPOINT_TABLE))
    previous_runtime = await DatabaseEventStream(old).append(runtime_event)
    await DatabaseEventCheckpointStore(old).save_last_processed_sequence(
        "runtime", previous_runtime.sequence
    )

    inbox = PrivateInbox(user=user)
    publication = PublishRoutedEvent(
        event=RoutedEvent(
            event_type="tool.completed",
            occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            origin=UserEventOrigin(user=user),
            payload={"description": "雪 café"},
        ),
        destinations=frozenset({inbox}),
    )
    upgraded = await prepared_sqlite_runtime(path)
    try:
        stream = DatabaseRoutedEventStream(upgraded.database)
        routed = await stream.publish(publication)
        deleted = await stream.publish(publication)
        second_runtime = await DatabaseEventStream(upgraded.database).append(
            runtime_event
        )
        async with upgraded.database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            await session.delete(
                DELIVERY_TABLE, DeleteQuery(Equals(DELIVERY_POSITION, deleted.position))
            )
            await session.delete(
                OCCURRENCE_TABLE,
                DeleteQuery(Equals(OCCURRENCE_POSITION, deleted.position)),
            )
    finally:
        await upgraded.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        caller = CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(
                issuer=DeclaredIssuer(value=user.issuer), subject=user.subject
            ),
        )
        reopened_stream = DatabaseRoutedEventStream(reopened.database)
        assert await reopened_stream.read(
            RoutedEventReader(
                caller=caller,
                authorized_group_instances=frozenset(),
                grant_snapshot_position=await reopened_stream.current_position(),
                active_channel_grants=frozenset(),
                active_shared_feed_grants=frozenset(),
            ),
            ReadRoutedEvents(destination=inbox, after_position=0, limit=10),
        ) == RoutedEventPage(events=(routed,))
        assert await reopened_stream.current_position() == deleted.position
        assert (await reopened_stream.publish(publication)).position > deleted.position
        assert second_runtime.sequence == previous_runtime.sequence + 1
        assert (
            await DatabaseEventCheckpointStore(
                reopened.database
            ).get_last_processed_sequence("runtime")
            == previous_runtime.sequence
        )
        runtime_stream = DatabaseEventStream(reopened.database)
        assert await runtime_stream.list_after(0, 10) == [
            previous_runtime,
            second_runtime,
        ]
        assert await runtime_stream.list_after_types(
            0, 10, (runtime_event.event_type,)
        ) == [previous_runtime, second_runtime]
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_exists", [False, True])
async def test_sqlite_schema_leaves_retired_recipient_table_untouched(
    tmp_path: Path,
    legacy_exists: bool,
) -> None:
    path = tmp_path / "retired-recipient-table.sqlite3"
    if legacy_exists:
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TABLE messaging_recipient_events (document TEXT)"
            )
            connection.execute(
                "INSERT INTO messaging_recipient_events VALUES ('preserved')"
            )
    runtime = await prepared_sqlite_runtime(path)
    try:
        with closing(sqlite3.connect(path)) as connection:
            table = connection.execute(
                "SELECT name FROM sqlite_schema WHERE name = 'messaging_recipient_events'"
            ).fetchone()
            if legacy_exists:
                assert table == ("messaging_recipient_events",)
                assert connection.execute(
                    "SELECT document FROM messaging_recipient_events"
                ).fetchall() == [("preserved",)]
            else:
                assert table is None
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_sqlite_rolls_back_occurrence_and_deliveries_if_fanout_fails(
    tmp_path: Path,
) -> None:
    path = tmp_path / "routed-rollback.sqlite3"
    runtime = await prepared_sqlite_runtime(path)
    try:
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER reject_second_delivery BEFORE INSERT ON messaging_routed_deliveries "
                "WHEN EXISTS (SELECT 1 FROM messaging_routed_deliveries) "
                "BEGIN SELECT RAISE(ABORT, 'rejected second delivery'); END"
            )
        stream = DatabaseRoutedEventStream(runtime.database)
        user = EventUser(issuer="issuer", subject="owner")
        command = PublishRoutedEvent(
            event=RoutedEvent(
                event_type="tool.completed",
                occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                origin=UserEventOrigin(user=user),
                payload={},
            ),
            destinations=frozenset(
                {PrivateInbox(user=user), ChannelFeed(channel_id="ops")}
            ),
        )

        with pytest.raises(sqlite3.IntegrityError, match="rejected second delivery"):
            await stream.publish(command)

        assert await stream.current_position() == 0
        with closing(sqlite3.connect(path)) as connection:
            assert connection.execute(
                "SELECT COUNT(*) FROM messaging_routed_occurrences"
            ).fetchone() == (0,)
            assert connection.execute(
                "SELECT COUNT(*) FROM messaging_routed_deliveries"
            ).fetchone() == (0,)
    finally:
        await runtime.shutdown()
