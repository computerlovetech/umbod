from hashlib import sha256

import pytest
from psycopg import sql

from tests.umbod.infrastructure.persistence.postgresql.support import (
    PostgreSQLNamespace,
)
from umbod.core.persistence.query import NonReusingIntegerKeyCodec
from umbod.infrastructure.persistence.postgresql import open_postgresql_database
from umbod.infrastructure.persistence.postgresql.baseline import NON_REUSING_KEYS
from umbod.infrastructure.persistence.postgresql.baseline_ddl import (
    TABLE_DEFINITIONS,
    create_table,
)
from umbod.infrastructure.persistence.postgresql.compiler import PostgreSQLCompiler
from umbod.infrastructure.persistence.postgresql.schema_preparation import (
    POSTGRESQL_REVISIONS,
    V3_SUBSCRIPTION_GRANTS,
    V4_SKILL_SOURCE_SETUPS,
    V5_DATA_MIGRATIONS,
    V5_PERSONAL_TOOL_CATALOGUE,
    V6_CONNECTOR_DELETION_REVIEWS,
    migrate_postgresql_schema,
)
from umbod.infrastructure.persistence.schema_preparation import (
    APPLICATION_PERSISTENCE_TABLES,
)


def test_migrations_match_application_table_ddl() -> None:
    compiler = PostgreSQLCompiler("snapshot")
    assert tuple(
        create_table("snapshot", name, definition).as_string()
        for name, definition in (*TABLE_DEFINITIONS, V3_SUBSCRIPTION_GRANTS, V4_SKILL_SOURCE_SETUPS, V5_PERSONAL_TOOL_CATALOGUE, V5_DATA_MIGRATIONS, V6_CONNECTOR_DELETION_REVIEWS)
    ) == tuple(
        compiler.create_table(table).statement.as_string()
        for table in APPLICATION_PERSISTENCE_TABLES
    )


def test_baseline_table_ddl_remains_frozen_when_compiler_changes() -> None:
    ddl = "\n".join(
        create_table("snapshot", name, definition).as_string()
        for name, definition in TABLE_DEFINITIONS
    )
    assert (
        sha256(ddl.encode()).hexdigest()
        == "aaee2a2fdbba19ed950ee881a2e657d1cfc77266a947a20f044a613dbed7f72f"
    )


def test_baseline_matches_non_reusing_key_policies() -> None:
    assert NON_REUSING_KEYS == tuple(
        (table.name, table.key_codec.fields[0].name)
        for table in APPLICATION_PERSISTENCE_TABLES
        if isinstance(table.key_codec, NonReusingIntegerKeyCodec)
    )


@pytest.mark.asyncio
async def test_migration_commits_once_without_compiling_live_tables(
    namespace: PostgreSQLNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(PostgreSQLCompiler, "create_table")
    async with open_postgresql_database(
        namespace.dsn, schema=namespace.schema
    ) as database:
        assert (
            await migrate_postgresql_schema(database, namespace.schema)
            == POSTGRESQL_REVISIONS
        )
        ledger = sql.Identifier(namespace.schema, "__umbod_migrations")
        cursor = await namespace.control.execute(
            sql.SQL("SELECT version, name FROM {} ORDER BY version").format(ledger)
        )
        assert await cursor.fetchall() == [
            (revision.version, revision.name) for revision in POSTGRESQL_REVISIONS
        ]
        assert await migrate_postgresql_schema(database, namespace.schema) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["filesystem_nodes", "__umbod_integer_key_history"])
async def test_recorded_baseline_refuses_to_recreate_missing_tables(
    namespace: PostgreSQLNamespace, name: str
) -> None:
    table = sql.Identifier(namespace.schema, name)
    async with open_postgresql_database(
        namespace.dsn, schema=namespace.schema
    ) as database:
        await migrate_postgresql_schema(database, namespace.schema)
        await namespace.control.execute(sql.SQL("DROP TABLE {}").format(table))
        with pytest.raises(ValueError, match="missing"):
            await migrate_postgresql_schema(database, namespace.schema)
    cursor = await namespace.control.execute(
        "SELECT pg_catalog.to_regclass(%s)", (table.as_string(),)
    )
    assert await cursor.fetchone() == (None,)


@pytest.mark.asyncio
async def test_reopening_rejects_deletion_reviews_without_an_interaction_key(
    namespace: PostgreSQLNamespace,
) -> None:
    async with open_postgresql_database(namespace.dsn, schema=namespace.schema) as database:
        await migrate_postgresql_schema(database, namespace.schema)
        table = sql.Identifier(namespace.schema, "connector_deletion_reviews")
        cursor = await namespace.control.execute(
            "SELECT conname FROM pg_catalog.pg_constraint "
            "WHERE conrelid = pg_catalog.to_regclass(%s) AND contype = 'p'",
            (table.as_string(),),
        )
        [(constraint,)] = await cursor.fetchall()
        await namespace.control.execute(
            sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(table, sql.Identifier(constraint))
        )
        with pytest.raises(ValueError, match=r"connector_deletion_reviews.*primary key"):
            await migrate_postgresql_schema(database, namespace.schema)


@pytest.mark.asyncio
async def test_existing_sequence_table_without_key_history_is_not_adopted(
    namespace: PostgreSQLNamespace,
) -> None:
    table = sql.Identifier(namespace.schema, "messaging_events")
    await namespace.control.execute(
        sql.SQL("CREATE TABLE {} (sequence BIGINT)").format(table)
    )
    async with open_postgresql_database(
        namespace.dsn, schema=namespace.schema
    ) as database:
        with pytest.raises(ValueError, match="explicit migration"):
            await migrate_postgresql_schema(database, namespace.schema)
