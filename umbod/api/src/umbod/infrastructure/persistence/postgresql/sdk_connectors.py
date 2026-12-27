from hashlib import blake2b
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.migrations.sdk_connectors import DESCRIPTIONS, SDK_TABLES, upgrade_sdk_records


SDK_DESCRIPTION_KIND = "(connector_kind = ANY (ARRAY['native'::text, 'downstream_mcp'::text, 'sdk'::text]))"


def primary_key_name(table: str) -> str:
    return "__umbod_pk_" + blake2b(table.encode(), digest_size=16).hexdigest()


class _PostgreSQLUpgrade:
    def __init__(self, connection: AsyncConnection[DictRow], schema: str) -> None:
        self.connection = connection
        self.schema = schema

    async def query(self, table: str, statement: str, *parameters: object) -> list[dict[str, Any]]:
        query = sql.SQL(statement).format(sql.Identifier(self.schema, table))
        cursor = await self.connection.execute(query, parameters)
        return await cursor.fetchall()

    async def replace_description_constraint(self) -> None:
        table = sql.Identifier(self.schema, DESCRIPTIONS)
        await self.connection.execute(
            sql.SQL("ALTER TABLE {} DROP CONSTRAINT __umbod_description_kind").format(table)
        )
        await self.connection.execute(sql.SQL(
            "UPDATE {} SET connector_id = 'sdk:' || pg_catalog.substr(connector_id, 10), "
            "connector_kind = 'sdk' WHERE connector_kind = 'portable'"
        ).format(table))
        await self.connection.execute(sql.SQL(
            "ALTER TABLE {} ADD CONSTRAINT __umbod_description_kind CHECK ({})"
        ).format(table, sql.SQL(SDK_DESCRIPTION_KIND)))


async def migrate_sdk_connectors(connection: AsyncConnection[DictRow], schema: str) -> None:
    cursor = await connection.execute(
        "SELECT relname FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON c.relnamespace = n.oid "
        "WHERE n.nspname = %s", (schema,),
    )
    names = {row["relname"] for row in await cursor.fetchall()}
    if not SDK_TABLES.keys() <= names or not names.isdisjoint(SDK_TABLES.values()):
        raise PersistenceStartupError("SDK migration: missing predecessor or conflicting SDK tables")
    await upgrade_sdk_records(_PostgreSQLUpgrade(connection, schema))
    for old, new in SDK_TABLES.items():
        await connection.execute(sql.SQL("ALTER TABLE {} RENAME TO {}").format(
            sql.Identifier(schema, old), sql.Identifier(new),
        ))
        await connection.execute(sql.SQL("ALTER TABLE {} RENAME CONSTRAINT {} TO {}").format(
            sql.Identifier(schema, new), sql.Identifier(primary_key_name(old)), sql.Identifier(primary_key_name(new)),
        ))
