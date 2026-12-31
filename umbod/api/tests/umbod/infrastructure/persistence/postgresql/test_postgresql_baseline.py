from hashlib import sha256

import pytest
from psycopg import sql

from tests.umbod.infrastructure.persistence.postgresql.support import (
    PostgreSQLNamespace,
)
from tests.umbod.infrastructure.persistence.historical_connectors import (
    HISTORICAL_ROWS, REOPEN_ROWS, assert_reopened_state,
)
from tests.umbod.infrastructure.persistence.review_upgrade import V6_REVIEWS, assert_reviews_preserved
from umbod.infrastructure.persistence.migrations import apply_migrations
from umbod.infrastructure.persistence.migrations.grant_scopes import SCOPED_TABLES
from umbod.infrastructure.persistence.postgresql.grant_targets import KIND_CHECK, grant_ddl
from umbod.infrastructure.persistence.migrations.sdk_connectors import SDK_TABLES
from umbod.infrastructure.persistence.postgresql.migrations import PostgreSQLMigrationHistory
from umbod.infrastructure.persistence.postgresql.sdk_connectors import primary_key_name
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
    V8_INSTALLED_CONNECTORS,
    V11_WEBHOOKS,
    V12_BOUNDARIES,
    migrate_postgresql_schema,
    postgresql_migrations,
)
from umbod.infrastructure.persistence.schema_preparation import (
    APPLICATION_PERSISTENCE_TABLES,
)


def test_migrations_match_application_table_ddl() -> None:
    compiler = PostgreSQLCompiler("snapshot")

    def current(name: str, definition: sql.SQL) -> str:
        table = SDK_TABLES.get(name, name)
        if name == "agent_credentials":
            definition = sql.SQL(definition.as_string().replace('"group_instance_id" TEXT COLLATE pg_catalog."C" NOT NULL, ', ""))
        return create_table("snapshot", table, definition).as_string().replace(primary_key_name(name), primary_key_name(table))

    reviews = (
        create_table("snapshot", *V6_CONNECTOR_DELETION_REVIEWS).as_string()
        .replace("connector_deletion_reviews", "administrator_action_reviews")
        .replace("connector_id", "target_key")
        .replace("__umbod_pk_633ff9b01c0b6ce9cf8a3814bd835bce", "__umbod_pk_ac2f1d506c6e91ccc2f639f405c88960")
    )
    definitions = (*TABLE_DEFINITIONS, V3_SUBSCRIPTION_GRANTS, V4_SKILL_SOURCE_SETUPS, V5_PERSONAL_TOOL_CATALOGUE, V5_DATA_MIGRATIONS)
    assert {
        *(
            current(name, definition)
            for name, definition in definitions
            if name not in HISTORICAL_ROWS and name not in ("explicit_group_grants", "mcp_group_capability_permissions", "skill_group_grants")
        ),
        reviews,
        *(current(name, definition) for name, definition in V8_INSTALLED_CONNECTORS),
        current(*V11_WEBHOOKS),
        current(*V12_BOUNDARIES),
        *(grant_ddl("snapshot", table).as_string().replace(KIND_CHECK, "") for table in SCOPED_TABLES),
    } == {
        compiler.create_table(table).statement.as_string()
        for table in APPLICATION_PERSISTENCE_TABLES
    }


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
async def test_reopening_preserves_retired_and_unrelated_records(namespace: PostgreSQLNamespace) -> None:
    async with namespace.open_database() as database:
        await migrate_postgresql_schema(database, namespace.schema)
    for name, row in REOPEN_ROWS.items():
        await namespace.control.execute(
            sql.SQL("INSERT INTO {} VALUES ({})").format(
                sql.Identifier(namespace.schema, name),
                sql.SQL(", ").join(sql.Placeholder() for _ in row),
            ),
            row,
        )

    async with namespace.open_database() as reopened:
        assert await migrate_postgresql_schema(reopened, namespace.schema) == ()
        await assert_reopened_state(reopened)
    for name, row in REOPEN_ROWS.items():
        result = await namespace.control.execute(
            sql.SQL("SELECT * FROM {}").format(sql.Identifier(namespace.schema, name))
        )
        assert await result.fetchall() == [row]


@pytest.mark.asyncio
async def test_v6_upgrade_preserves_connector_reviews(namespace: PostgreSQLNamespace) -> None:
    async with open_postgresql_database(namespace.dsn, schema=namespace.schema) as database:
        async with database.schema_connection() as connection:
            await apply_migrations(
                PostgreSQLMigrationHistory(connection, namespace.schema), postgresql_migrations(connection, namespace.schema)[:6],
            )
        schema = sql.Identifier(namespace.schema)
        async with namespace.control.transaction():
            await namespace.control.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
            await namespace.control.execute(V6_REVIEWS)
            before = await namespace.control.execute("SELECT * FROM connector_deletion_reviews ORDER BY interaction_id")
            original = await before.fetchall()

        assert await migrate_postgresql_schema(database, namespace.schema) == POSTGRESQL_REVISIONS[6:]
        after = await namespace.control.execute(
            sql.SQL(
                "SELECT interaction_id, payload, expires_at, target_key FROM {}.administrator_action_reviews ORDER BY interaction_id"
            ).format(schema)
        )
        assert await after.fetchall() == original
        await assert_reviews_preserved(database)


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
        table = sql.Identifier(namespace.schema, "administrator_action_reviews")
        cursor = await namespace.control.execute(
            "SELECT conname FROM pg_catalog.pg_constraint "
            "WHERE conrelid = pg_catalog.to_regclass(%s) AND contype = 'p'",
            (table.as_string(),),
        )
        [(constraint,)] = await cursor.fetchall()
        await namespace.control.execute(
            sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(table, sql.Identifier(constraint))
        )
        with pytest.raises(ValueError, match=r"administrator_action_reviews.*primary key"):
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
