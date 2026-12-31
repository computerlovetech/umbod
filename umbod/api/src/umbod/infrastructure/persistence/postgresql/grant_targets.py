from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

from umbod.infrastructure.persistence.migrations.grant_scopes import (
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
from umbod.infrastructure.persistence.postgresql.baseline import (
    ApplicationIndex,
    check_grant_key,
    ensure_index,
    validate_legacy_grant_indexes,
)
from umbod.infrastructure.persistence.postgresql.sdk_connectors import primary_key_name


RESOURCE_INDEX = ApplicationIndex(
    "__umbod_explicit_grant_resource", EXPLICIT.name, ("resource_kind", "resource_key"), False
)
SCOPE_INDEX = ApplicationIndex(
    "__umbod_explicit_grant_scope", EXPLICIT.name, ("resource_kind", "resource_scope"), False
)
KIND_CHECK = " CHECK (target_kind IN ('group', 'agent'))"


def grant_ddl(schema: str, table: GrantTable) -> sql.Composed:
    columns = [
        sql.SQL("{} {} NOT NULL{}").format(
            sql.Identifier(name),
            sql.SQL("BIGINT") if name == "revision" else sql.SQL('TEXT COLLATE pg_catalog."C"'),
            sql.SQL(KIND_CHECK) if name == "target_kind" else sql.SQL(""),
        )
        for name in table.columns
    ]
    return sql.SQL("CREATE TABLE {} ({}, CONSTRAINT {} PRIMARY KEY ({}))").format(
        sql.Identifier(schema, table.name),
        sql.SQL(", ").join(columns),
        sql.Identifier(primary_key_name(table.name)),
        sql.SQL(", ").join(map(sql.Identifier, table.key)),
    )


async def migrate_grant_targets(connection: AsyncConnection[DictRow], schema: str) -> None:
    for name, key in LEGACY_KEYS.items():
        await check_grant_key(connection, schema, name, list(key))
    await validate_legacy_grant_indexes(connection, schema)
    explicit = await connection.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(schema, "explicit_group_grants")))
    groups = await connection.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(schema, "mcp_group_capability_permissions")))
    agents = await connection.execute(sql.SQL(
        "SELECT g.agent_id, g.revision, g.direct, c.removed FROM {} g "
        "LEFT JOIN {} c ON c.agent_id = g.agent_id"
    ).format(sql.Identifier(schema, "agent_connector_grants"), sql.Identifier(schema, "agent_credentials")))
    grants = upgraded_grants(await explicit.fetchall(), await groups.fetchall(), await agents.fetchall())
    for table, rows in grants.items():
        await connection.execute(grant_ddl(schema, table))
        relation = sql.Identifier(schema, table.name)
        placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in table.columns)
        async with connection.cursor() as cursor:
            await cursor.executemany(sql.SQL("INSERT INTO {} VALUES ({})").format(relation, placeholders), rows)
            await cursor.execute(sql.SQL("SELECT * FROM {}").format(relation))
            verify_grants(rows, [tuple(row.values()) for row in await cursor.fetchall()])
    await ensure_index(connection, schema, RESOURCE_INDEX, method="btree", create=True)
    for name in LEGACY_KEYS:
        await connection.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(schema, name)))


async def migrate_grant_scopes(connection: AsyncConnection[DictRow], schema: str) -> None:
    await validate_grant_tables(connection, schema, revision=15)
    explicit = sql.Identifier(schema, EXPLICIT.name)
    await connection.execute(
        sql.SQL('ALTER TABLE {} ADD COLUMN resource_scope TEXT COLLATE pg_catalog."C"').format(explicit)
    )
    async with connection.cursor() as cursor:
        await cursor.execute(sql.SQL(
            "SELECT target_kind, target_id, resource_kind, resource_key, action FROM {}"
        ).format(explicit))
        rows = scoped_grants(await cursor.fetchall())
        await cursor.executemany(
            sql.SQL(
                "UPDATE {} SET resource_scope = %s WHERE target_kind = %s AND target_id = %s "
                "AND resource_kind = %s AND resource_key = %s AND action = %s"
            ).format(explicit),
            ((row[-1], *row[:-1]) for row in rows),
        )
        await cursor.execute(sql.SQL(
            "SELECT target_kind, target_id, resource_kind, resource_key, action, resource_scope FROM {}"
        ).format(explicit))
        verify_grants(rows, [tuple(row.values()) for row in await cursor.fetchall()])
    await connection.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN resource_scope SET NOT NULL").format(explicit))
    await ensure_index(connection, schema, SCOPE_INDEX, method="btree", create=True)


async def validate_grant_tables(
    connection: AsyncConnection[DictRow], schema: str, *, revision: int
) -> None:
    await ensure_index(connection, schema, RESOURCE_INDEX, method="btree", create=False)
    if revision == 16:
        await ensure_index(connection, schema, SCOPE_INDEX, method="btree", create=False)
    for table in SCOPED_TABLES if revision == 16 else GRANT_TABLES:
        await check_grant_key(connection, schema, table.name, list(table.key))
        cursor = await connection.execute(
            "SELECT attname, attnotnull, pg_catalog.format_type(atttypid, atttypmod) AS type "
            "FROM pg_catalog.pg_attribute WHERE attrelid = pg_catalog.to_regclass(%s) "
            "AND attnum > 0 AND NOT attisdropped",
            (sql.Identifier(schema, table.name).as_string(connection),),
        )
        columns = {(row["attname"], row["attnotnull"], row["type"]) for row in await cursor.fetchall()}
        if columns != {(name, True, "bigint" if name == "revision" else "text") for name in table.columns}:
            raise ValueError("Incompatible PostgreSQL grant columns")
        checks = await connection.execute(
            "SELECT conname, convalidated, pg_catalog.pg_get_expr(conbin, conrelid) AS definition "
            "FROM pg_catalog.pg_constraint WHERE conrelid = pg_catalog.to_regclass(%s) AND contype = 'c'",
            (sql.Identifier(schema, table.name).as_string(connection),),
        )
        expected = [{
            "conname": f"{table.name}_target_kind_check",
            "convalidated": True,
            "definition": "(target_kind = ANY (ARRAY['group'::text, 'agent'::text]))",
        }] if revision == 14 else []
        if await checks.fetchall() != expected:
            raise ValueError("Incompatible PostgreSQL grant constraints")
