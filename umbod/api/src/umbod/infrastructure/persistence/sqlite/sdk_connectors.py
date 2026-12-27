from typing import Any

from aiosqlite import Connection

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.migrations.sdk_connectors import SDK_TABLES, upgrade_sdk_records

from .baseline import CREATE_CAPABILITY_DESCRIPTION_OVERRIDES


_CURRENT_DESCRIPTIONS = CREATE_CAPABILITY_DESCRIPTION_OVERRIDES.replace("'portable'", "'sdk'")


class _SQLiteUpgrade:
    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    async def query(self, table: str, statement: str, *parameters: object) -> list[dict[str, Any]]:
        query = statement.format(f'"{table}"').replace("%s", "?")
        async with self.connection.execute(query, parameters) as cursor:
            return [dict(row) for row in await cursor.fetchall()]

    async def replace_description_constraint(self) -> None:
        await self.connection.execute(
            "ALTER TABLE connector_capability_description_overrides RENAME TO __umbod_v9_descriptions"
        )
        await self.connection.execute(_CURRENT_DESCRIPTIONS)
        await self.connection.execute(
            "INSERT INTO connector_capability_description_overrides "
            "(connector_id, connector_kind, state, description, revision) "
            "SELECT CASE WHEN connector_kind = 'portable' THEN 'sdk:' || substr(connector_id, 10) ELSE connector_id END, "
            "CASE WHEN connector_kind = 'portable' THEN 'sdk' ELSE connector_kind END, state, description, revision "
            "FROM __umbod_v9_descriptions"
        )
        await self.connection.execute("DROP TABLE __umbod_v9_descriptions")


async def migrate_sdk_connectors(connection: Connection) -> None:
    async with connection.execute("SELECT name FROM sqlite_schema") as cursor:
        names = {row[0].lower() for row in await cursor.fetchall()}
    if not SDK_TABLES.keys() <= names or not names.isdisjoint(SDK_TABLES.values()):
        raise PersistenceStartupError("SDK migration: missing predecessor or conflicting SDK tables")
    await upgrade_sdk_records(_SQLiteUpgrade(connection))
    for old, new in SDK_TABLES.items():
        await connection.execute(f'ALTER TABLE "{old}" RENAME TO "{new}"')


async def validate_description_constraint(connection: Connection) -> None:
    async with connection.execute(
        "SELECT sql FROM sqlite_schema WHERE name = 'connector_capability_description_overrides'"
    ) as cursor:
        row = await cursor.fetchone()
    if not row or "CHECK (connector_kind IN ('native', 'downstream_mcp', 'sdk'))" not in row[0]:
        raise PersistenceStartupError("SQLite capability description kind constraint is missing or incompatible")
