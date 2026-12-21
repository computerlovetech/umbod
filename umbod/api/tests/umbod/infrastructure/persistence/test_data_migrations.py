import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.core.connectors.downstream_mcp.stores.personal_tools_schema import (
    PERSONAL_TOOL_CATALOGUE_TABLE,
    PersonalToolCatalogueKey,
    PersonalToolCatalogueRecord,
)
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, InsertCommand, NoFilter, PersistenceOperationError, Query,
    Unordered, UpsertCommand,
)
from umbod.core.persistence.data_migrations import DATA_MIGRATIONS_TABLE, DataMigrationRecord, run_data_migration_once
from umbod.infrastructure.persistence.postgresql.schema_preparation import migrate_postgresql_schema

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def databases(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[tuple[Database, Database]]:
    if request.param == "postgresql":
        async with postgresql_namespace() as namespace, namespace.open_database() as first, namespace.open_database() as second:
            await migrate_postgresql_schema(first, namespace.schema)
            yield first, second
        return
    path = tmp_path / "migrations.sqlite"
    writer = await prepared_sqlite_runtime(path)
    try:
        reader = await prepared_sqlite_runtime(path)
        try:
            yield writer.database, reader.database
        finally:
            await reader.shutdown()
    finally:
        await writer.shutdown()


async def test_concurrent_starts_run_each_migration_id_once(databases: tuple[Database, Database]) -> None:
    first, second = databases
    async with first.read_session() as session:
        assert await session.find_many(DATA_MIGRATIONS_TABLE, Query(NoFilter(), AllFields(), Unordered())) == ()
    entered = asyncio.Event()
    contender_started = asyncio.Event()
    calls = 0

    async def action(session: DatabaseSession) -> None:
        nonlocal calls
        calls += 1
        entered.set()
        await contender_started.wait()

    async def contend() -> None:
        await entered.wait()
        contender_started.set()
        await run_data_migration_once(second, "first", action)

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        tasks.create_task(run_data_migration_once(first, "first", action))
        tasks.create_task(contend())

    assert calls == 1
    async with second.read_session() as session:
        marker, = await session.find_many(DATA_MIGRATIONS_TABLE, Query(NoFilter(), AllFields(), Unordered()))
    assert marker.migration_id == "first"
    assert datetime.fromisoformat(marker.completed_at).utcoffset() == timedelta(0)

    await run_data_migration_once(second, "second", action)
    assert calls == 2
    async with first.read_session() as session:
        markers = await session.find_many(DATA_MIGRATIONS_TABLE, Query(NoFilter(), AllFields(), Unordered()))
    assert {row.migration_id for row in markers} == {"first", "second"}
    assert marker in markers


@pytest.mark.parametrize("failure", ["action", "marker_conflict"])
async def test_failed_migration_rolls_back_catalogue_and_retries(
    databases: tuple[Database, Database], failure: str,
) -> None:
    first, second = databases
    key = PersonalToolCatalogueKey(
        namespace="trusted", connector_id="personal", configuration_revision="revision",
        endpoint_digest="endpoint", fingerprint="contract",
    )
    row = PersonalToolCatalogueRecord(**key.model_dump(), document="encrypted")

    async def save(session: DatabaseSession) -> None:
        await session.upsert(PERSONAL_TOOL_CATALOGUE_TABLE, UpsertCommand(key=key, row=row))

    async def fail_after_save(session: DatabaseSession) -> None:
        await save(session)
        if failure == "action":
            raise PersistenceOperationError("action failed")
        conflicting = DataMigrationRecord(migration_id="catalogue", completed_at="2026-01-01T00:00:00+00:00")
        assert await session.insert(DATA_MIGRATIONS_TABLE, InsertCommand(row=conflicting))

    with pytest.raises(PersistenceOperationError):
        await run_data_migration_once(first, "catalogue", fail_after_save)

    async with second.read_session() as session:
        assert await session.find_many(DATA_MIGRATIONS_TABLE, Query(NoFilter(), AllFields(), Unordered())) == ()
        assert await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered())) == ()

    await run_data_migration_once(second, "catalogue", save)
    async with first.read_session() as session:
        marker, = await session.find_many(DATA_MIGRATIONS_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        assert marker.migration_id == "catalogue"
        assert await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered())) == (row,)
