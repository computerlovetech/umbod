from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest
import pytest_asyncio
from psycopg import sql

from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.core.persistence import Database
from umbod.infrastructure.persistence.migrations import Revision, apply_migrations
from umbod.infrastructure.persistence.postgresql import open_postgresql_database
from umbod.infrastructure.persistence.postgresql.migrations import PostgreSQLMigrationHistory
from umbod.infrastructure.persistence.postgresql.schema_preparation import migrate_postgresql_schema, postgresql_migrations
from umbod.infrastructure.persistence.sqlite.factories import create_unpooled_sqlite_database
from umbod.infrastructure.persistence.sqlite.migrations import SQLiteMigrationHistory
from umbod.infrastructure.persistence.sqlite.schema_preparation import SQLiteCurrentSchemaPreparation, sqlite_migrations


@dataclass(frozen=True)
class Upgrade:
    backend: Literal["sqlite", "postgresql"]
    database: Database
    prepare: Callable[[int], Awaitable[None]]
    apply: Callable[[], Awaitable[tuple[Revision, ...]]]
    query: Callable[..., Awaitable[list[tuple[object, ...]]]]

    table_names: Callable[[], Awaitable[set[str]]]

    async def insert(self, table: str, *values: object) -> None:
        placeholders = ", ".join("%s" for _ in values)
        await self.query(f"INSERT INTO {table} VALUES ({placeholders})", *values)


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def upgrade(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Upgrade]:
    if request.param == "sqlite":
        sqlite = create_unpooled_sqlite_database(str(tmp_path / "upgrade.db"), create_parent_dirs=True)

        async def sqlite_prepare(version: int) -> None:
            async with sqlite.schema_connection() as connection:
                await apply_migrations(SQLiteMigrationHistory(connection), sqlite_migrations(connection)[:version])

        async def sqlite_query(query: str, *values: object) -> list[tuple[object, ...]]:
            async with sqlite.schema_connection() as connection:
                async with connection.execute(query.replace("%s", "?"), values) as cursor:
                    return [tuple(row) for row in await cursor.fetchall()]

        async def sqlite_tables() -> set[str]:
            return {str(name) for name, in await sqlite_query("SELECT name FROM sqlite_schema WHERE type = 'table'")}

        yield Upgrade("sqlite", sqlite, sqlite_prepare, SQLiteCurrentSchemaPreparation(sqlite).migrate, sqlite_query, sqlite_tables)
        return
    async with postgresql_namespace() as namespace, open_postgresql_database(namespace.dsn, schema=namespace.schema) as postgres:
        async def postgres_prepare(version: int) -> None:
            async with postgres.schema_connection() as connection:
                await apply_migrations(
                    PostgreSQLMigrationHistory(connection, namespace.schema), postgresql_migrations(connection, namespace.schema)[:version],
                )

        async def postgres_query(query: str, *values: object) -> list[tuple[object, ...]]:
            async with namespace.control.transaction():
                await namespace.control.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(namespace.schema)))
                cursor = await namespace.control.execute(sql.SQL(query), values)
                return await cursor.fetchall() if cursor.description else []

        async def postgres_apply() -> tuple[Revision, ...]:
            return await migrate_postgresql_schema(postgres, namespace.schema)

        async def postgres_tables() -> set[str]:
            rows = await postgres_query("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = %s", namespace.schema)
            return {str(name) for name, in rows}

        yield Upgrade("postgresql", postgres, postgres_prepare, postgres_apply, postgres_query, postgres_tables)
