from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

from umbod.infrastructure.persistence.migrations import Revision
from umbod.infrastructure.persistence.postgresql.key_history import table_exists


class PostgreSQLMigrationHistory:
    def __init__(self, connection: AsyncConnection[DictRow], schema: str) -> None:
        self._connection = connection
        self._table = sql.Identifier(schema, "__umbod_migrations")

    async def load(self) -> tuple[Revision, ...]:
        if not await table_exists(self._connection, self._table):
            return ()
        async with self._connection.cursor() as cursor:
            await cursor.execute(
                sql.SQL("SELECT version, name FROM {} ORDER BY version").format(
                    self._table
                )
            )
            return tuple(
                Revision.model_validate(row) for row in await cursor.fetchall()
            )

    async def record(self, revision: Revision) -> None:
        await self._connection.execute(
            sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} ("
                "version INTEGER PRIMARY KEY CHECK (version > 0), name TEXT NOT NULL UNIQUE, "
                "applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            ).format(self._table)
        )
        await self._connection.execute(
            sql.SQL("INSERT INTO {} (version, name) VALUES (%s, %s)").format(
                self._table
            ),
            (revision.version, revision.name),
        )
