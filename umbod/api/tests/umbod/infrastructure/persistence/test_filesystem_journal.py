from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg import sql

from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.core.callers.models import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.core.filesystem.errors import StorageFailure
from umbod.core.filesystem.events.models import Change, ChangeKind
from umbod.core.filesystem.models import NodeKind, NodeMetadata, UnspecifiedContentType
from umbod.core.filesystem.namespace import ROOT_ID
from umbod.core.filesystem.stores.events import append_change, high_watermark, read_changes
from umbod.core.filesystem.stores.namespace import DatabaseNamespace
from umbod.core.messaging import (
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
from umbod.core.messaging.journal import current_position
from umbod.core.messaging.stores.routed_schema import (
    DELIVERY_POSITION,
    DELIVERY_TABLE,
    OCCURRENCE_POSITION,
    OCCURRENCE_TABLE,
)
from umbod.core.persistence import (
    AllFields,
    Database,
    GreaterThan,
    PersistenceBusyError,
    Query,
    TransactionMode,
    Unordered,
)
from umbod.infrastructure.persistence.postgresql import open_postgresql_database
from umbod.infrastructure.persistence.postgresql.schema_preparation import migrate_postgresql_schema
from umbod.infrastructure.persistence.sqlite.factories import create_unpooled_sqlite_database
from umbod.infrastructure.persistence.sqlite.schema_preparation import SQLiteCurrentSchemaPreparation

pytestmark = pytest.mark.asyncio


def _reader(user: EventUser, position: int) -> RoutedEventReader:
    return RoutedEventReader(
        caller=CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(
                issuer=DeclaredIssuer(value=user.issuer), subject=user.subject
            ),
        ),
        authorized_group_instances=frozenset(),
        grant_snapshot_position=position,
        active_channel_grants=frozenset(),
        active_shared_feed_grants=frozenset(),
    )


def _publication(inbox: PrivateInbox) -> PublishRoutedEvent:
    return PublishRoutedEvent(
        event=RoutedEvent(
            event_type="tool.completed",
            occurred_at=datetime.now(timezone.utc),
            origin=UserEventOrigin(user=inbox.user),
            payload={"result": "complete"},
        ),
        destinations=frozenset({inbox}),
    )


async def _assert_serialized_journal(writer: Database, replica: Database) -> None:
    publisher = DatabaseRoutedEventStream(writer)
    subscriber = DatabaseRoutedEventStream(replica)
    user = EventUser(issuer="issuer", subject="owner")
    inbox = PrivateInbox(user=user)
    publication = _publication(inbox)
    initial = await publisher.publish(publication)
    first = Change(
        sequence=0, event_id=uuid4(), occurred_at=datetime.now(timezone.utc),
        kind=ChangeKind.CONTENT_CHANGED, node_id=uuid4(), revision=2,
        child_id=None, namespace_root_id=None,
    )
    second = replace(first, event_id=uuid4(), revision=3)
    async with replica.read_session() as snapshot:
        assert await current_position(snapshot, stream="routed") == initial.position
        async with writer.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await append_change(session, first)
            position = await high_watermark(session)
            assert position > initial.position
            assert await high_watermark(snapshot) == 0
            with pytest.raises(PersistenceBusyError):
                async with replica.session(mode=TransactionMode.TRY_SERIALIZED_WRITE):
                    pytest.fail("A concurrent writer bypassed serialization")
        assert await subscriber.current_position() == initial.position
        routed = await publisher.publish(publication)
        assert routed.position > position
        assert await current_position(snapshot, stream="routed") == initial.position
        assert await high_watermark(snapshot) == 0

    async def abort_write() -> None:
        async with replica.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await append_change(session, replace(second, event_id=uuid4()))
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        await abort_write()

    async with replica.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await high_watermark(session) == position
        await append_change(session, second)
    async with writer.read_session() as snapshot:
        latest = await high_watermark(snapshot)
        assert latest > routed.position
        assert await read_changes(
            snapshot, kind=first.kind, node_id=first.node_id, after=0, through=position, limit=2,
        ) == [replace(first, sequence=position)]
        assert await read_changes(
            snapshot, kind=first.kind, node_id=first.node_id, after=position, through=latest, limit=2,
        ) == [replace(second, sequence=latest)]
    assert await subscriber.current_position() == routed.position
    assert await subscriber.read(
        _reader(user, routed.position),
        ReadRoutedEvents(destination=inbox, after_position=0, limit=3),
    ) == RoutedEventPage(events=(initial, routed))


async def test_sqlite_snapshot_never_skips_late_commit(tmp_path: Path) -> None:
    path = str(tmp_path / "journal.sqlite")
    writer = create_unpooled_sqlite_database(path, create_parent_dirs=True)
    await SQLiteCurrentSchemaPreparation(writer).migrate()
    replica = create_unpooled_sqlite_database(path, create_parent_dirs=True)
    await _assert_serialized_journal(writer, replica)


async def test_postgresql_snapshot_never_skips_late_commit() -> None:
    async with postgresql_namespace() as namespace:
        async with (
            open_postgresql_database(namespace.dsn, schema=namespace.schema) as writer,
            namespace.open_database() as replica,
        ):
            await migrate_postgresql_schema(writer, namespace.schema)
            await _assert_serialized_journal(writer, replica)


async def test_failed_sqlite_delivery_rolls_back_namespace_mutation(tmp_path: Path) -> None:
    database = create_unpooled_sqlite_database(str(tmp_path / "failed.sqlite"), create_parent_dirs=True)
    await SQLiteCurrentSchemaPreparation(database).migrate()
    async with database.schema_connection() as connection:
        await connection.execute(
            "CREATE TRIGGER reject_change BEFORE INSERT ON messaging_routed_deliveries "
            "BEGIN SELECT RAISE(ABORT, 'rejected'); END"
        )
    await _assert_namespace_rollback(database)


async def test_failed_postgresql_delivery_rolls_back_namespace_mutation() -> None:
    async with postgresql_namespace() as namespace:
        async with open_postgresql_database(namespace.dsn, schema=namespace.schema) as database:
            await migrate_postgresql_schema(database, namespace.schema)
            await namespace.control.execute(
                sql.SQL("ALTER TABLE {} ADD CONSTRAINT reject_change CHECK (false)").format(
                    sql.Identifier(namespace.schema, "messaging_routed_deliveries")
                )
            )
            await _assert_namespace_rollback(database)


async def _assert_namespace_rollback(database: Database) -> None:
    namespace = DatabaseNamespace(database)
    await namespace.get_root()
    with pytest.raises(StorageFailure):
        await namespace.create_node(
            ROOT_ID, "file", NodeKind.FILE,
            NodeMetadata(content_type=UnspecifiedContentType(), attributes={}),
        )
    assert await namespace.list_children(ROOT_ID) == []
    async with database.read_session() as session:
        assert await high_watermark(session) == 0
        assert await session.find_one(
            OCCURRENCE_TABLE,
            Query(GreaterThan(OCCURRENCE_POSITION, 0), AllFields(), Unordered()),
        ) is None
        assert await session.find_one(
            DELIVERY_TABLE,
            Query(GreaterThan(DELIVERY_POSITION, 0), AllFields(), Unordered()),
        ) is None
