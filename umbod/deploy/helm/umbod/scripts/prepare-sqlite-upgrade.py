import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from umbod.infrastructure.persistence.migrations import apply_migrations
from umbod.infrastructure.persistence.sqlite.factories import (
    create_unpooled_sqlite_database,
)
from umbod.infrastructure.persistence.sqlite.migrations import SQLiteMigrationHistory
from umbod.infrastructure.persistence.sqlite.schema_preparation import (
    SQLITE_REVISIONS,
    sqlite_migrations,
)

DATABASE_URI = "file:/app/data/umbod.sqlite3?mode=rw"
DRAFT_ID = "8c45b1a3-71a5-40d1-a503-4ed1ca09846a"
LAST_REVISION = "SELECT version, name FROM __umbod_migrations ORDER BY version DESC LIMIT 1"


def read_checkpoint(db: sqlite3.Connection) -> tuple[str, int]:
    row = db.execute(
        "SELECT consumer_id, sequence FROM messaging_checkpoints WHERE consumer_id = ?", ("upgrade-test",)
    ).fetchone()
    if row != ("upgrade-test", 42):
        raise AssertionError(f"Unexpected upgrade checkpoint: {row}")
    return row


async def prepare(path: Path, checkpoint: tuple[str, int]) -> None:
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    async with database.schema_connection() as connection:
        await apply_migrations(SQLiteMigrationHistory(connection), sqlite_migrations(connection)[:9])
        await connection.execute("INSERT INTO messaging_checkpoints VALUES (?, ?)", checkpoint)
        await connection.execute("INSERT INTO portable_connector_shared_drafts VALUES (?)", (DRAFT_ID,))


def verify(db: sqlite3.Connection) -> None:
    revision = db.execute(LAST_REVISION).fetchone()
    if revision != (9, "sqlite_capability_grant_ids"):
        raise AssertionError(f"Unexpected upgrade source revision: {revision}")
    read_checkpoint(db)
    if db.execute("SELECT draft_id FROM portable_connector_shared_drafts").fetchall() != [(DRAFT_ID,)]:
        raise AssertionError("Expected the portable shared draft")


def main() -> None:
    with closing(sqlite3.connect(DATABASE_URI, uri=True)) as destination:
        if destination.execute(LAST_REVISION).fetchone() != (SQLITE_REVISIONS[-1].version + 1, "future"):
            raise AssertionError("Expected the rejected future revision")
        if destination.execute("SELECT COUNT(*) FROM connector_capability_description_overrides").fetchone() != (0,):
            raise AssertionError("Expected no capability description overrides")
        checkpoint = read_checkpoint(destination)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "upgrade.sqlite3"
            asyncio.run(prepare(path, checkpoint))
            with closing(sqlite3.connect(path)) as staged:
                verify(staged)
                staged.backup(destination)
    with closing(sqlite3.connect(DATABASE_URI, uri=True)) as restored:
        verify(restored)


if __name__ == "__main__":
    main()
