import asyncio
import sqlite3
from pathlib import Path

import pytest
from psycopg import sql
from psycopg.errors import CheckViolation

from tests.support.explicit_group_grants import register_group_instance
from tests.support.groups import delete_group
from tests.umbod.infrastructure.persistence.postgresql.support import (
    postgresql_namespace,
)
from umbod.core.groups import GroupDeleted, GroupInUse
from umbod.core.messaging import (
    ChannelFeed,
    SubscriptionGrantResult,
    grant_boundaries,
    journal,
)
from umbod.core.messaging.stores.routed_schema import (
    DELIVERY_TABLE,
    HEAD_TABLE,
    OCCURRENCE_TABLE,
)
from umbod.core.messaging.subscription_grants import ChannelSubscriptionService
from umbod.core.persistence import (
    AllFields,
    Database,
    NoFilter,
    Query,
    Unordered,
)
from umbod.infrastructure.persistence.postgresql.schema_preparation import (
    migrate_postgresql_schema,
)
from umbod.infrastructure.persistence.sqlite.factories import (
    create_unpooled_sqlite_database,
)
from umbod.infrastructure.persistence.sqlite.schema_preparation import (
    SQLiteCurrentSchemaPreparation,
)

pytestmark = pytest.mark.asyncio

_CHANNEL = ChannelFeed(channel_id="Team/速報 ")


async def _assert_concurrent_grants(writer: Database, replica: Database) -> None:
    group = await register_group_instance(writer, "team")
    service = ChannelSubscriptionService(writer)
    other = ChannelSubscriptionService(replica)
    results = await asyncio.gather(
        service.grant(_CHANNEL, group), other.grant(_CHANNEL, group)
    )
    assert results == [SubscriptionGrantResult.APPLIED] * 2
    assert await delete_group(replica, "team") == GroupInUse()
    async with replica.read_session() as session:
        stream = grant_boundaries.group_stream(_CHANNEL, group)
        position = await journal.current_position(session, stream=stream)
        assert position > 0
        assert (
            len(
                await journal.read(
                    session,
                    stream=stream,
                    topic="activation",
                    after=0,
                    through=position,
                    limit=2,
                )
            )
            == 1
        )


async def _assert_failed_marker_rolls_back(
    database: Database, error: type[Exception]
) -> None:
    group = await register_group_instance(database, "rollback")
    service = ChannelSubscriptionService(database)
    with pytest.raises(error):
        await service.grant(_CHANNEL, group)
    assert await delete_group(database, "rollback") == GroupDeleted()
    async with database.read_session() as session:
        for table in (OCCURRENCE_TABLE, DELIVERY_TABLE, HEAD_TABLE):
            assert (
                await session.find_one(
                    table, Query(NoFilter(), AllFields(), Unordered())
                )
                is None
            )


async def test_sqlite_serializes_concurrent_grants(tmp_path: Path) -> None:
    path = str(tmp_path / "grants.sqlite")
    writer = create_unpooled_sqlite_database(path, create_parent_dirs=True)
    await SQLiteCurrentSchemaPreparation(writer).migrate()
    await _assert_concurrent_grants(
        writer, create_unpooled_sqlite_database(path, create_parent_dirs=True)
    )


async def test_sqlite_marker_failure_rolls_back_assignment_and_deliveries(
    tmp_path: Path,
) -> None:
    database = create_unpooled_sqlite_database(
        str(tmp_path / "rollback.sqlite"), create_parent_dirs=True
    )
    await SQLiteCurrentSchemaPreparation(database).migrate()
    async with database.schema_connection() as connection:
        await connection.execute(
            "CREATE TRIGGER reject_marker BEFORE INSERT ON messaging_routed_head "
            "BEGIN SELECT RAISE(ABORT, 'rejected'); END"
        )
    await _assert_failed_marker_rolls_back(database, sqlite3.IntegrityError)


async def test_postgresql_serializes_concurrent_grants() -> None:
    async with postgresql_namespace() as namespace:
        async with (
            namespace.open_database() as writer,
            namespace.open_database() as replica,
        ):
            await migrate_postgresql_schema(writer, namespace.schema)
            await _assert_concurrent_grants(writer, replica)


async def test_postgresql_marker_failure_rolls_back_assignment_and_deliveries() -> None:
    async with postgresql_namespace() as namespace:
        async with namespace.open_database() as database:
            await migrate_postgresql_schema(database, namespace.schema)
            await namespace.control.execute(
                sql.SQL(
                    "ALTER TABLE {} ADD CONSTRAINT reject_marker CHECK (false)"
                ).format(sql.Identifier(namespace.schema, "messaging_routed_head"))
            )
            await _assert_failed_marker_rolls_back(database, CheckViolation)
