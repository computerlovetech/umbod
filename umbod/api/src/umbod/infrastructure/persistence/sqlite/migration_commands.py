import asyncio
import sqlite3
from pathlib import Path

import aiosqlite

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.migrations import (
    MigrationStatus,
    Revision,
    migration_status,
)
from umbod.infrastructure.persistence.sqlite.factories import (
    create_unpooled_sqlite_database,
)
from umbod.infrastructure.persistence.sqlite.migrations import SQLiteMigrationHistory
from umbod.infrastructure.persistence.sqlite.schema_preparation import (
    SQLITE_REVISIONS,
    SQLiteCurrentSchemaPreparation,
)


def _read_only_uri(path: str) -> str:
    location = Path(path)
    location.stat()
    return location.absolute().as_uri() + "?mode=ro"


class SQLiteMigrations:
    def __init__(self, path: str) -> None:
        self._path = path

    async def status(self) -> MigrationStatus:
        try:
            uri = await asyncio.to_thread(_read_only_uri, self._path)
        except FileNotFoundError:
            return MigrationStatus((), SQLITE_REVISIONS)
        try:
            async with aiosqlite.connect(uri, uri=True) as connection:
                await connection.execute("BEGIN")
                return await migration_status(
                    SQLiteMigrationHistory(connection), SQLITE_REVISIONS
                )
        except sqlite3.Error:
            raise PersistenceStartupError(
                "Cannot read SQLite migration history"
            ) from None

    async def apply(self) -> tuple[Revision, ...]:
        database = create_unpooled_sqlite_database(
            self._path, create_parent_dirs=True
        )
        try:
            return await SQLiteCurrentSchemaPreparation(database).migrate()
        except sqlite3.Error:
            raise PersistenceStartupError("Cannot migrate SQLite database") from None
