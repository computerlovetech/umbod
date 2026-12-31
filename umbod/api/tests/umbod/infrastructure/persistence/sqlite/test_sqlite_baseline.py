import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import pytest

from tests.umbod.infrastructure.persistence.historical_connectors import (
    HISTORICAL_ROWS, REOPEN_ROWS, assert_reopened_state,
)
from tests.umbod.infrastructure.persistence.review_upgrade import V6_REVIEWS, assert_reviews_preserved

from umbod.infrastructure.persistence.schema_preparation import APPLICATION_PERSISTENCE_TABLES
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.migrations import apply_migrations
from umbod.infrastructure.persistence.migrations.grant_scopes import SCOPED_TABLES
from umbod.infrastructure.persistence.sqlite.grant_targets import current_grant_ddl
from umbod.infrastructure.persistence.sqlite.migrations import SQLiteMigrationHistory
from umbod.infrastructure.persistence.sqlite.baseline import V1_INDEXES, V1_TABLES
from umbod.infrastructure.persistence.sqlite.compiler import SQLiteCompiler
from umbod.infrastructure.persistence.sqlite.factories import create_unpooled_sqlite_database
from umbod.infrastructure.persistence.sqlite.schema_preparation import (
    SQLITE_REVISIONS,
    V3_SUBSCRIPTION_GRANTS,
    V4_SKILL_SOURCE_SETUPS,
    V5_DATA_MIGRATIONS,
    V5_PERSONAL_TOOL_CATALOGUE,
    V6_CONNECTOR_DELETION_REVIEWS,
    V8_INSTALLED_CONNECTORS,
    V11_WEBHOOKS,
    V12_BOUNDARIES,
    SQLiteCurrentSchemaPreparation,
    sqlite_migrations,
)
from umbod.infrastructure.persistence.sqlite.value_mapping import SQLiteValueMapper


def test_sqlite_v1_schema_remains_frozen() -> None:
    ddl = "\n".join((*V1_TABLES, *(index.statement for index in V1_INDEXES)))
    assert sha256(ddl.encode()).hexdigest() == "e3cd41d6dcceca77e7b5651d558f0a4b9f32b920bdee422a0154bdf00267f4d3"


def test_migrations_match_compiled_application_tables_except_sqlite_specific_definitions() -> None:
    compiler = SQLiteCompiler(SQLiteValueMapper())
    generic = {
        compiler.create_table(table).statement
        for table in APPLICATION_PERSISTENCE_TABLES
        if table.name not in {"connector_capability_description_overrides", "messaging_checkpoints"}
    }

    reviews = V6_CONNECTOR_DELETION_REVIEWS.replace(
        "connector_deletion_reviews", "administrator_action_reviews"
    ).replace("connector_id", "target_key")
    statements = {*V1_TABLES, V3_SUBSCRIPTION_GRANTS, V4_SKILL_SOURCE_SETUPS, V5_PERSONAL_TOOL_CATALOGUE, V5_DATA_MIGRATIONS, reviews, *V8_INSTALLED_CONNECTORS, V11_WEBHOOKS, V12_BOUNDARIES}
    credentials = next(statement for statement in statements if '"agent_credentials"' in statement)
    statements.remove(credentials)
    statements.add(credentials.replace('"group_instance_id" TEXT NOT NULL, ', ""))
    for name in ("explicit_group_grants", "mcp_group_capability_permissions", "skill_group_grants"):
        statements.remove(next(statement for statement in statements if f'"{name}"' in statement))
    statements.update(
        current_grant_ddl(table).replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS")
        for table in SCOPED_TABLES
    )
    for name in HISTORICAL_ROWS:
        statement, = (ddl for ddl in statements if ddl.startswith(f'CREATE TABLE IF NOT EXISTS "{name}" '))
        statements.remove(statement)
    statements = {statement.replace('"portable_', '"sdk_') for statement in statements}
    assert generic <= statements
    assert len(statements) == len(generic) + 2


@pytest.mark.asyncio
async def test_migrate_commits_all_application_tables_and_indexes_once(tmp_path: Path) -> None:
    path = tmp_path / "baseline.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    preparation = SQLiteCurrentSchemaPreparation(database)

    assert await preparation.migrate() == SQLITE_REVISIONS
    with closing(sqlite3.connect(path)) as connection:
        objects = connection.execute(
            "SELECT type, name FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
        ).fetchall()
    assert {name for kind, name in objects if kind == "table"} == {
        "__umbod_migrations",
        *HISTORICAL_ROWS,
        *(table.name for table in APPLICATION_PERSISTENCE_TABLES),
    }
    assert {name for kind, name in objects if kind == "index"} == {
        "filesystem_namespaces_root_uq",
        "filesystem_nodes_parent_name_idx",
        "personal_usage_events_day_idx",
        "personal_usage_events_owner_day_idx",
        "personal_usage_daily_day_idx",
        "personal_usage_tool_daily_day_idx",
        "downstream_mcp_connector_definitions_public_path_uq",
        "messaging_events_type_sequence_idx",
        "mcp_permission_groups_instance_id_uq",
        "explicit_grants_resource_idx",
        "explicit_grants_scope_idx",
        "skill_source_setups_key_uq",
        "administrator_action_reviews_target_idx",
        "messaging_webhooks_expiry_idx",
    }
    assert await preparation.migrate() == ()


@pytest.mark.asyncio
async def test_reopening_preserves_retired_and_unrelated_records(tmp_path: Path) -> None:
    path = tmp_path / "populated.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    await SQLiteCurrentSchemaPreparation(database).execute()
    with closing(sqlite3.connect(path)) as connection, connection:
        for name, row in REOPEN_ROWS.items():
            placeholders = ", ".join("?" for _ in row)
            connection.execute(f'INSERT INTO "{name}" VALUES ({placeholders})', row)

    reopened = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    await SQLiteCurrentSchemaPreparation(reopened).execute()
    await assert_reopened_state(reopened)
    with closing(sqlite3.connect(path)) as connection:
        for name, row in REOPEN_ROWS.items():
            assert connection.execute(f'SELECT * FROM "{name}"').fetchall() == [row]


@pytest.mark.asyncio
async def test_v6_upgrade_preserves_connector_reviews(tmp_path: Path) -> None:
    path = tmp_path / "reviews.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    preparation = SQLiteCurrentSchemaPreparation(database)
    async with database.schema_connection() as connection:
        await apply_migrations(SQLiteMigrationHistory(connection), sqlite_migrations(connection)[:6])
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(V6_REVIEWS)
        original = connection.execute("SELECT * FROM connector_deletion_reviews ORDER BY interaction_id").fetchall()

    assert await preparation.migrate() == SQLITE_REVISIONS[6:]
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT interaction_id, payload, expires_at, target_key FROM administrator_action_reviews ORDER BY interaction_id"
        ).fetchall() == original
    await assert_reviews_preserved(database)


@pytest.mark.asyncio
async def test_unconfirmed_grant_migration_rolls_back_settings_and_history(tmp_path: Path) -> None:
    path = tmp_path / "interrupted.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    async with database.schema_connection() as connection:
        await apply_migrations(SQLiteMigrationHistory(connection), sqlite_migrations(connection)[:9])
    identifier = "portable:aa19eb06-0935-48a5-b80e-5fb21ae43a1c"
    settings = '{"portable_connectors_enabled":false}'
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("INSERT INTO system_settings VALUES (1, ?)", (settings,))
        connection.execute(
            "INSERT INTO mcp_group_capability_permissions VALUES ('engineering', ?, 'tool', 'report', ?)",
            (identifier, "b" * 32),
        )
        connection.execute(
            "CREATE TRIGGER skip_migration BEFORE UPDATE ON mcp_group_capability_permissions BEGIN SELECT RAISE(IGNORE); END"
        )
    with pytest.raises(PersistenceStartupError, match="incomplete identity update"):
        await SQLiteCurrentSchemaPreparation(database).migrate()
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT MAX(version) FROM __umbod_migrations").fetchone() == (9,)
        assert connection.execute("SELECT settings FROM system_settings").fetchone() == (settings,)
        assert connection.execute("SELECT connector_id FROM mcp_group_capability_permissions").fetchone() == (identifier,)


@pytest.mark.asyncio
async def test_legacy_rebuild_uses_frozen_ddl_and_reopen_backfills_reservations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "legacy.sqlite"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE mcp_permission_groups (group_id TEXT PRIMARY KEY)")
        connection.execute("INSERT INTO mcp_permission_groups VALUES ('legacy')")
    monkeypatch.delattr(SQLiteCompiler, "create_table")
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    preparation = SQLiteCurrentSchemaPreparation(database)

    await preparation.migrate()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DELETE FROM mcp_permission_group_instance_reservations")
    await preparation.execute()

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT label FROM mcp_permission_groups "
            "JOIN mcp_permission_group_instance_reservations USING (instance_id) "
            "WHERE group_id = 'legacy'"
        ).fetchall() == [("legacy",)]


@pytest.mark.asyncio
async def test_index_validation_checks_definition_instead_of_ddl_formatting(tmp_path: Path) -> None:
    path = tmp_path / "indexes.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    preparation = SQLiteCurrentSchemaPreparation(database)
    await preparation.migrate()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DROP INDEX personal_usage_events_owner_day_idx")
        connection.execute("CREATE INDEX personal_usage_events_owner_day_idx ON personal_usage_events (owner_id,day)")
    assert await preparation.migrate() == ()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DROP INDEX personal_usage_events_owner_day_idx")
        connection.execute("CREATE INDEX personal_usage_events_owner_day_idx ON personal_usage_events (day,owner_id)")
    with pytest.raises(PersistenceStartupError, match="index"):
        await preparation.migrate()


@pytest.mark.asyncio
async def test_migration_rejects_deletion_reviews_without_an_interaction_key(tmp_path: Path) -> None:
    path = tmp_path / "reviews.sqlite"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE connector_deletion_reviews (interaction_id TEXT NOT NULL, "
            "payload TEXT NOT NULL, expires_at INTEGER NOT NULL, connector_id TEXT NOT NULL)"
        )
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    with pytest.raises(PersistenceStartupError, match=r"administrator_action_reviews.*primary key"):
        await SQLiteCurrentSchemaPreparation(database).migrate()


@pytest.mark.asyncio
async def test_readiness_does_not_recreate_missing_objects_after_v1(tmp_path: Path) -> None:
    path = tmp_path / "drift.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    preparation = SQLiteCurrentSchemaPreparation(database)
    await preparation.migrate()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DROP TABLE messaging_checkpoints")
        connection.execute("DROP INDEX personal_usage_events_day_idx")

    with pytest.raises(PersistenceStartupError, match="missing"):
        await preparation.execute()

    with closing(sqlite3.connect(path)) as connection:
        assert not connection.execute(
            "SELECT name FROM sqlite_schema WHERE name IN "
            "('skill_group_grants', 'messaging_checkpoints', 'personal_usage_events_day_idx')"
        ).fetchall()
