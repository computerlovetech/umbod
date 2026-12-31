from aiosqlite import Connection

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.migrations.grant_scopes import (
    SCOPED_EXPLICIT,
    SCOPED_TABLES,
    scoped_grants,
)
from umbod.infrastructure.persistence.migrations.grant_targets import (
    EXPLICIT,
    GRANT_TABLES,
    LEGACY_KEYS,
    GrantTable,
    upgraded_grants,
    verify_grants,
)
from umbod.infrastructure.persistence.sqlite.baseline import BaselineIndex, V1_INDEXES
from umbod.infrastructure.persistence.sqlite.current_schema import check_primary_key, validate_indexes


RESOURCE_INDEX = BaselineIndex(
    "explicit_grants_resource_idx", EXPLICIT.name, ("resource_kind", "resource_key"), False
)
SCOPE_INDEX = BaselineIndex(
    "explicit_grants_scope_idx", EXPLICIT.name, ("resource_kind", "resource_scope"), False
)
KIND_CHECK = " CHECK (target_kind IN ('group', 'agent'))"


def grant_ddl(table: GrantTable) -> str:
    fields = [
        f'"{name}" {"INTEGER" if name == "revision" else "TEXT"} NOT NULL'
        + (KIND_CHECK if name == "target_kind" else "")
        for name in table.columns
    ]
    key = ", ".join(f'"{name}"' for name in table.key)
    return f'CREATE TABLE "{table.name}" ({", ".join(fields)}, PRIMARY KEY ({key}))'


def current_grant_ddl(table: GrantTable) -> str:
    return grant_ddl(table).replace(KIND_CHECK, "")


async def _records(connection: Connection, statement: str) -> list[dict[str, object]]:
    async with connection.execute(statement) as cursor:
        return [dict(row) for row in await cursor.fetchall()]


async def migrate_grant_targets(connection: Connection) -> None:
    for name, key in LEGACY_KEYS.items():
        await check_primary_key(connection, name, key)
    await validate_indexes(connection, tuple(index for index in V1_INDEXES if index.table in LEGACY_KEYS))
    grants = upgraded_grants(
        await _records(connection, "SELECT * FROM explicit_group_grants"),
        await _records(connection, "SELECT * FROM mcp_group_capability_permissions"),
        await _records(connection, (
            "SELECT g.agent_id, g.revision, g.direct, c.removed FROM agent_connector_grants g "
            "LEFT JOIN agent_credentials c ON c.agent_id = g.agent_id"
        )),
    )
    for table, rows in grants.items():
        await connection.execute(grant_ddl(table))
        placeholders = ", ".join("?" for _ in table.columns)
        await connection.executemany(f'INSERT INTO "{table.name}" VALUES ({placeholders})', rows)
        async with connection.execute(f'SELECT * FROM "{table.name}"') as cursor:
            verify_grants(rows, [tuple(row) for row in await cursor.fetchall()])
    await connection.execute(RESOURCE_INDEX.statement)
    for name in LEGACY_KEYS:
        await connection.execute(f'DROP TABLE "{name}"')


async def migrate_grant_scopes(connection: Connection) -> None:
    await validate_grant_tables(connection, revision=15)
    await validate_indexes(connection, (RESOURCE_INDEX,))
    rows = scoped_grants(await _records(connection, "SELECT * FROM explicit_grants"))
    await connection.execute(
        current_grant_ddl(SCOPED_EXPLICIT).replace('"explicit_grants"', '"explicit_grants_v16"')
    )
    await connection.executemany(
        "INSERT INTO explicit_grants_v16 VALUES (?, ?, ?, ?, ?, ?)", rows
    )
    async with connection.execute("SELECT * FROM explicit_grants_v16") as cursor:
        verify_grants(rows, [tuple(row) for row in await cursor.fetchall()])
    await connection.execute("DROP TABLE explicit_grants")
    await connection.execute("ALTER TABLE explicit_grants_v16 RENAME TO explicit_grants")
    await connection.execute(RESOURCE_INDEX.statement)
    await connection.execute(SCOPE_INDEX.statement)


async def validate_grant_tables(connection: Connection, *, revision: int) -> None:
    for table in SCOPED_TABLES if revision == 16 else GRANT_TABLES:
        await check_primary_key(connection, table.name, table.key)
        async with connection.execute(
            'SELECT name, type, "notnull" FROM pragma_table_info(?)', (table.name,)
        ) as cursor:
            columns = {tuple(row) for row in await cursor.fetchall()}
        if columns != {(name, "INTEGER" if name == "revision" else "TEXT", 1) for name in table.columns}:
            raise PersistenceStartupError("Incompatible SQLite grant columns")
        async with connection.execute(
            "SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = ?", (table.name,)
        ) as cursor:
            definition = await cursor.fetchone()
        expected = grant_ddl(table) if revision == 14 else current_grant_ddl(table)
        if not definition or definition[0] != expected:
            raise PersistenceStartupError("Incompatible SQLite grant constraints")
