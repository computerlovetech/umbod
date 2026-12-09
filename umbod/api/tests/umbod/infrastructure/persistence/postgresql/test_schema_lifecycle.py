import asyncio
from datetime import datetime, timezone

import pytest
from messaging.models import MessagingEvent
from psycopg import sql

from tests.support.persistence_contracts import (
    GeneratedRow,
    non_reusing_generated_table,
    row,
    table,
)
from tests.umbod.infrastructure.persistence.postgresql.support import (
    PostgreSQLNamespace,
)
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.core.messaging import (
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
from umbod.core.persistence import (
    AllFields,
    Database,
    DeleteQuery,
    Equals,
    GeneratedIntegerKeyInsertCommand,
    InsertCommand,
    NoFilter,
    OrderBy,
    Query,
    TransactionMode,
)
from umbod.infrastructure.persistence.postgresql import open_postgresql_database
from umbod.infrastructure.persistence.postgresql.schema_preparation import (
    prepare_postgresql_application_schema,
)
from umbod.infrastructure.persistence.schema_preparation import (
    prepare_application_schema,
)


@pytest.mark.asyncio
async def test_fresh_application_schema_supports_messaging_without_sqlite_preparation(
    namespace: PostgreSQLNamespace,
) -> None:
    async with asyncio.timeout(10), namespace.open_database() as database:
        await prepare_application_schema(database)
        stream = DatabaseEventStream(database)
        event = MessagingEvent(
            event_type="connector.configuration.changed", subject="stored"
        )
        appended = await stream.append(event)
        assert await stream.list_after(sequence=0, limit=1) == [appended]


@pytest.mark.asyncio
async def test_routed_events_survive_postgresql_reopen_and_filter_before_limit(
    namespace: PostgreSQLNamespace,
) -> None:
    issuer = "https://identity.example"
    user = EventUser(issuer=issuer, subject="r" * 4096)
    inbox = PrivateInbox(user=user)
    caller = CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(
            issuer=DeclaredIssuer(value=issuer), subject=user.subject
        ),
    )
    event = RoutedEvent(
        event_type="tool.completed",
        occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        origin=UserEventOrigin(user=user),
        payload={"description": "visible"},
    )
    async with namespace.open_database() as first:
        await prepare_postgresql_application_schema(first, namespace.schema)
        stream = DatabaseRoutedEventStream(first)
        other_inbox = PrivateInbox(
            user=EventUser(issuer=issuer, subject="another-user")
        )
        await stream.publish(
            PublishRoutedEvent(event=event, destinations=frozenset({other_inbox}))
        )
        expected = await stream.publish(
            PublishRoutedEvent(event=event, destinations=frozenset({inbox}))
        )

    async with namespace.open_database() as reopened:
        await prepare_postgresql_application_schema(reopened, namespace.schema)
        stream = DatabaseRoutedEventStream(reopened)
        result = await stream.read(
            RoutedEventReader(
                caller=caller,
                authorized_group_instances=frozenset(),
                grant_snapshot_position=await stream.current_position(),
                active_channel_grants=frozenset(),
                active_shared_feed_grants=frozenset(),
            ),
            ReadRoutedEvents(destination=inbox, after_position=0, limit=1),
        )

    assert result == RoutedEventPage(events=(expected,))


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_exists", [False, True])
async def test_postgresql_schema_leaves_retired_recipient_table_untouched(
    namespace: PostgreSQLNamespace,
    legacy_exists: bool,
) -> None:
    retired = sql.Identifier(namespace.schema, "messaging_recipient_events")
    if legacy_exists:
        await namespace.control.execute(
            sql.SQL("CREATE TABLE {} (document TEXT)").format(retired)
        )
        await namespace.control.execute(
            sql.SQL("INSERT INTO {} VALUES ('preserved')").format(retired)
        )
    async with namespace.open_database() as database:
        await prepare_postgresql_application_schema(database, namespace.schema)
    cursor = await namespace.control.execute(
        "SELECT to_regclass(%s) IS NOT NULL", (retired.as_string(),)
    )
    assert await cursor.fetchone() == (legacy_exists,)
    if legacy_exists:
        cursor = await namespace.control.execute(
            sql.SQL("SELECT document FROM {}").format(retired)
        )
        assert await cursor.fetchall() == [("preserved",)]


@pytest.mark.asyncio
async def test_reopening_prepared_schema_preserves_rows_and_deleted_key_history(
    namespace: PostgreSQLNamespace,
) -> None:
    records, sequence = non_reusing_generated_table()
    retained = GeneratedRow(sequence=1, payload="retained")
    high = GeneratedRow(sequence=1000, payload="deleted")
    query = Query(NoFilter(), AllFields(), OrderBy((sequence,)))

    async with namespace.open_database() as first:
        await first.ensure_schema((records,))
        async with first.session(mode=TransactionMode.READ_WRITE) as writer:
            await writer.insert(records, InsertCommand(row=retained))
            await writer.insert(records, InsertCommand(row=high))
        async with first.session(mode=TransactionMode.READ_WRITE) as writer:
            await writer.delete(records, DeleteQuery(Equals(sequence, high.sequence)))

    async with namespace.open_database() as reopened:
        await reopened.ensure_schema((records,))
        async with reopened.session(mode=TransactionMode.READ_WRITE) as writer:
            allocated = await writer.insert_generated_integer_key(
                records,
                GeneratedIntegerKeyInsertCommand(
                    GeneratedRow(sequence=0, payload="appended"), sequence
                ),
            )
        async with reopened.read_session() as reader:
            stored = await reader.find_many(records, query)

    assert allocated > high.sequence
    assert stored == (retained, GeneratedRow(sequence=allocated, payload="appended"))


@pytest.mark.asyncio
async def test_independent_pools_can_prepare_the_same_fresh_schema_concurrently(
    namespace: PostgreSQLNamespace,
) -> None:
    records, _, record_id, _ = table("shared_preparation")
    ready = asyncio.Barrier(2)
    sample = row("retained", "shared")

    async def prepare(database: Database) -> None:
        await ready.wait()
        await database.ensure_schema((records,))

    async with namespace.open_database() as first, namespace.open_database() as second:
        async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            tasks.create_task(prepare(first))
            tasks.create_task(prepare(second))
        async with first.session(mode=TransactionMode.READ_WRITE) as writer:
            await writer.insert(records, InsertCommand(row=sample))
        async with second.read_session() as reader:
            assert await reader.find_many(
                records, Query(NoFilter(), AllFields(), OrderBy((record_id,)))
            ) == (sample,)


@pytest.mark.asyncio
async def test_application_tables_do_not_collide_with_primary_key_index_names(
    namespace: PostgreSQLNamespace,
) -> None:
    first, _, _, _ = table("alpha")
    second, _, _, _ = table("alpha_pkey")
    async with namespace.open_database() as database:
        await database.ensure_schema((first, second))
        async with database.session(mode=TransactionMode.READ_WRITE) as writer:
            assert await writer.insert(second, InsertCommand(row=row("stored")))


@pytest.mark.asyncio
async def test_schema_preparation_rejects_an_existing_relation_that_is_not_a_table(
    namespace: PostgreSQLNamespace,
) -> None:
    records, _, _, _ = table("existing_view")
    await namespace.control.execute(
        sql.SQL("CREATE VIEW {} AS SELECT 1 AS value").format(
            sql.Identifier(namespace.schema, records.name)
        )
    )
    async with namespace.open_database() as database:
        with pytest.raises(ValueError, match="not a table"):
            await database.ensure_schema((records,))


@pytest.mark.asyncio
async def test_typed_mutations_cannot_target_the_private_key_history(
    namespace: PostgreSQLNamespace,
) -> None:
    records, _ = non_reusing_generated_table()
    history, _, _, _ = table("__umbod_integer_key_history")
    async with namespace.open_database() as database:
        await database.ensure_schema((records,))
        async with database.session(mode=TransactionMode.READ_WRITE) as writer:
            with pytest.raises(ValueError, match="reserved"):
                await writer.delete(history, DeleteQuery(NoFilter()))


@pytest.mark.asyncio
async def test_pool_factory_rejects_unsupported_schema_name_before_opening_connections() -> (
    None
):
    with pytest.raises(ValueError, match="identifier"):
        async with open_postgresql_database("", schema="test%name"):
            pytest.fail("Opened a pool for an unsupported schema identifier")
