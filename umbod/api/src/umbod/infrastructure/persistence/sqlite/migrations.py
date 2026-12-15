from aiosqlite import Connection

from umbod.infrastructure.persistence.migrations import IncompatibleMigrationHistory, Revision


class SQLiteMigrationHistory:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    async def load(self) -> tuple[Revision, ...]:
        async with self._connection.execute(
            "SELECT type FROM sqlite_schema WHERE name = '__umbod_migrations' COLLATE NOCASE"
        ) as cursor:
            table = await cursor.fetchone()
        if table is None:
            return ()
        if table[0] != "table":
            raise IncompatibleMigrationHistory("Invalid SQLite migration history relation")
        async with self._connection.execute(
            "SELECT version, name FROM __umbod_migrations ORDER BY version"
        ) as cursor:
            return tuple(
                Revision(version=version, name=name)
                for version, name in await cursor.fetchall()
            )

    async def record(self, revision: Revision) -> None:
        await self._connection.execute(
            "CREATE TABLE IF NOT EXISTS __umbod_migrations ("
            "version INTEGER PRIMARY KEY CHECK (version > 0), name TEXT NOT NULL UNIQUE, "
            "applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        await self._connection.execute(
            "INSERT INTO __umbod_migrations (version, name) VALUES (?, ?)",
            (revision.version, revision.name),
        )
