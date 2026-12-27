import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from umbod.config import AppConfig
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.infrastructure.persistence.migrations import (
    IncompatibleMigrationHistory,
    Migration,
    Revision,
    apply_migrations,
)
from umbod.infrastructure.persistence.sqlite.factories import (
    create_unpooled_sqlite_database,
)
from umbod.infrastructure.persistence.sqlite.migrations import SQLiteMigrationHistory
from umbod.infrastructure.persistence.sqlite.schema_preparation import (
    SQLITE_REVISIONS,
    SQLiteCurrentSchemaPreparation,
)


@pytest.mark.asyncio
async def test_future_history_blocks_startup_without_schema_changes(
    tmp_path: Path,
) -> None:
    future_version = SQLITE_REVISIONS[-1].version + 1
    path = tmp_path / "future.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    preparation = SQLiteCurrentSchemaPreparation(database)
    await preparation.execute()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO __umbod_migrations (version, name) VALUES (?, 'future')", (future_version,)
        )
        connection.execute("DROP TABLE messaging_checkpoints")

    with pytest.raises(IncompatibleMigrationHistory, match="newer"):
        await preparation.execute()

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT version FROM __umbod_migrations ORDER BY version"
        ).fetchall() == [(revision.version,) for revision in SQLITE_REVISIONS] + [(future_version,)]
        assert not connection.execute(
            "PRAGMA table_info(messaging_checkpoints)"
        ).fetchall()


@pytest.mark.asyncio
async def test_malformed_revision_is_rejected_without_exposing_stored_values(
    tmp_path: Path,
) -> None:
    path = tmp_path / "malformed.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    preparation = SQLiteCurrentSchemaPreparation(database)
    await preparation.execute()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE __umbod_migrations SET name = 'private value' WHERE version = 1")

    config = AppConfig(connector_store={"type": "sqlite", "sqlite_path": str(path)})
    runtime = ConfiguredPersistenceRuntimeProvider(config.connector_store).create()
    try:
        with pytest.raises(PersistenceStartupError, match="malformed") as error:
            await runtime.readiness.ensure_ready()
        assert "private value" not in str(error.value)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_recorded_baseline_does_not_replay_legacy_upgrade_on_schema_drift(
    tmp_path: Path,
) -> None:
    path = tmp_path / "drift.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    preparation = SQLiteCurrentSchemaPreparation(database)
    await preparation.execute()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("ALTER TABLE agent_credentials DROP COLUMN removed")

    with pytest.raises(PersistenceStartupError, match="agent_credentials"):
        await preparation.execute()


@pytest.mark.asyncio
async def test_failed_batch_rolls_back_ddl_and_history_before_retry(
    tmp_path: Path,
) -> None:
    path = tmp_path / "retry.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    async with database.schema_connection() as connection:
        await connection.execute("CREATE TABLE source (value TEXT)")
        await connection.execute("INSERT INTO source VALUES ('preserved')")

    async def migrate() -> None:
        async with database.schema_connection() as connection:

            async def add_column() -> None:
                await connection.execute("ALTER TABLE source ADD COLUMN copied TEXT")

            async def copy_values() -> None:
                await connection.execute("UPDATE source SET copied = value")
                await connection.execute(
                    "INSERT INTO destination SELECT copied FROM source"
                )

            await apply_migrations(
                SQLiteMigrationHistory(connection),
                (
                    Migration(Revision(version=1, name="add_column"), add_column),
                    Migration(Revision(version=2, name="copy_values"), copy_values),
                ),
            )

    with pytest.raises(sqlite3.OperationalError, match="no such table: destination"):
        await migrate()
    with closing(sqlite3.connect(path)) as connection, connection:
        assert connection.execute("SELECT * FROM source").fetchall() == [("preserved",)]
        assert not connection.execute(
            "PRAGMA table_info(__umbod_migrations)"
        ).fetchall()
        connection.execute("CREATE TABLE destination (value TEXT)")

    await migrate()
    await migrate()
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT * FROM destination").fetchall() == [
            ("preserved",)
        ]
        assert connection.execute(
            "SELECT version FROM __umbod_migrations ORDER BY version"
        ).fetchall() == [(1,), (2,)]
