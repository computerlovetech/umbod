from dataclasses import dataclass
from typing import Literal

from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

from umbod.infrastructure.persistence.migrations.grant_targets import LEGACY_KEYS
from umbod.infrastructure.persistence.migrations.skill_grants import RETIRED_GRANT_TABLES
from umbod.infrastructure.persistence.migrations.sdk_connectors import SDK_TABLES
from umbod.infrastructure.persistence.postgresql.sdk_connectors import SDK_DESCRIPTION_KIND
from umbod.infrastructure.persistence.postgresql.baseline_ddl import (
    TABLE_DEFINITIONS,
    create_table,
)
from umbod.infrastructure.persistence.postgresql.key_history import table_exists


@dataclass(frozen=True)
class ApplicationIndex:
    name: str
    table: str
    columns: tuple[str, ...]
    unique: bool


@dataclass(frozen=True)
class _Check:
    name: str
    table: str
    condition: str


_INDEXES = (
    ApplicationIndex(
        "__umbod_filesystem_namespace_root",
        "filesystem_namespaces",
        ("root_node_id",),
        True,
    ),
    ApplicationIndex("__umbod_usage_day", "personal_usage_events", ("day",), False),
    ApplicationIndex(
        "__umbod_usage_owner_day", "personal_usage_events", ("owner_id", "day"), False
    ),
    ApplicationIndex(
        "__umbod_usage_daily_day", "personal_usage_daily", ("day",), False
    ),
    ApplicationIndex(
        "__umbod_usage_tool_daily_day", "personal_usage_tool_daily", ("day",), False
    ),
    ApplicationIndex(
        "__umbod_downstream_public_path",
        "downstream_mcp_connector_definitions",
        ("public_path",),
        True,
    ),
    ApplicationIndex(
        "__umbod_event_type_sequence",
        "messaging_events",
        ("event_type", "sequence"),
        False,
    ),
    ApplicationIndex(
        "__umbod_permission_group_instance",
        "mcp_permission_groups",
        ("instance_id",),
        True,
    ),
    ApplicationIndex(
        "__umbod_explicit_group_grant_resource",
        "explicit_group_grants",
        ("resource_kind", "resource_key"),
        False,
    ),
)
_DESCRIPTION_TABLE = "connector_capability_description_overrides"
_CHECKS = (
    _Check("__umbod_checkpoint_sequence", "messaging_checkpoints", "(sequence >= 0)"),
    _Check(
        "__umbod_description_kind",
        _DESCRIPTION_TABLE,
        "(connector_kind = ANY (ARRAY['native'::text, 'downstream_mcp'::text, 'portable'::text]))",
    ),
    _Check("__umbod_description_revision", _DESCRIPTION_TABLE, "(revision > 0)"),
    _Check(
        "__umbod_description_state",
        _DESCRIPTION_TABLE,
        "(((state = 'system'::text) AND (description IS NULL)) OR "
        "((state = 'overridden'::text) AND (description IS NOT NULL) AND "
        "((length(TRIM(BOTH FROM description)) >= 1) AND (length(TRIM(BOTH FROM description)) <= 300))))",
    ),
)


async def ensure_index(
    connection: AsyncConnection[DictRow],
    schema: str,
    index: ApplicationIndex,
    *,
    method: Literal["btree", "hash"],
    create: bool,
) -> None:
    relation = sql.Identifier(schema, index.table)
    columns = sql.SQL(", ").join(sql.Identifier(column) for column in index.columns)
    async with connection.cursor() as cursor:
        await cursor.execute(
            "SELECT i.indisvalid AND i.indisready AND i.indisunique = %s "
            "AND i.indrelid = pg_catalog.to_regclass(%s) "
            "AND i.indexprs IS NULL AND i.indpred IS NULL AND i.indnkeyatts = i.indnatts "
            "AND am.amname = %s "
            "AND ARRAY(SELECT pg_catalog.pg_get_indexdef(i.indexrelid, number, false) "
            "FROM generate_series(1, i.indnatts) AS number ORDER BY number) = %s::text[] AS matches "
            "FROM pg_catalog.pg_class c LEFT JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid "
            "LEFT JOIN pg_catalog.pg_am am ON am.oid = c.relam "
            "WHERE c.oid = pg_catalog.to_regclass(%s)",
            (
                index.unique,
                relation.as_string(connection),
                method,
                list(index.columns),
                sql.Identifier(schema, index.name).as_string(connection),
            ),
        )
        existing = await cursor.fetchone()
        if existing is None and create:
            await cursor.execute(
                sql.SQL("CREATE {}INDEX {} ON {} USING {} ({})").format(
                    sql.SQL("UNIQUE ") if index.unique else sql.SQL(""),
                    sql.Identifier(index.name),
                    relation,
                    sql.Identifier(method),
                    columns,
                )
            )
        elif existing != {"matches": True}:
            raise ValueError(
                f"PostgreSQL application index {index.name} has an incompatible definition"
            )


async def _ensure_check(
    connection: AsyncConnection[DictRow], schema: str, check: _Check, *, create: bool
) -> None:
    relation = sql.Identifier(schema, check.table)
    async with connection.cursor() as cursor:
        await cursor.execute(
            "SELECT convalidated AND contype = 'c' AND NOT connoinherit AS valid, "
            "pg_catalog.pg_get_expr(conbin, conrelid) AS definition "
            "FROM pg_catalog.pg_constraint WHERE conrelid = pg_catalog.to_regclass(%s) AND conname = %s",
            (relation.as_string(connection), check.name),
        )
        existing = await cursor.fetchone()
        if existing is None and create:
            await cursor.execute(
                sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} CHECK ({})").format(
                    relation,
                    sql.Identifier(check.name),
                    sql.SQL(check.condition),
                )
            )
        elif existing != {"valid": True, "definition": check.condition}:
            raise ValueError(
                f"PostgreSQL application constraint {check.name} has an incompatible definition"
            )


async def check_grant_key(
    connection: AsyncConnection[DictRow], schema: str, table: str, columns: list[str]
) -> None:
    relation = sql.Identifier(schema, table).as_string(connection)
    async with connection.cursor() as cursor:
        await cursor.execute(
            "SELECT ARRAY(SELECT pg_catalog.pg_get_indexdef(i.indexrelid, number, false) "
            "FROM generate_series(1, i.indnkeyatts) AS number ORDER BY number) AS columns "
            "FROM pg_catalog.pg_index i WHERE i.indrelid = pg_catalog.to_regclass(%s) "
            "AND i.indisprimary AND i.indisvalid AND i.indisready AND i.indimmediate",
            (relation,),
        )
        if await cursor.fetchone() != {"columns": columns}:
            raise ValueError(
                f"PostgreSQL {table} has an incompatible primary key"
            )


_HISTORY = "__umbod_integer_key_history"
NON_REUSING_KEYS = (
    ("messaging_events", "sequence"),
    ("messaging_routed_occurrences", "position"),
)


async def _ensure_key_history(
    connection: AsyncConnection[DictRow], schema: str, *, create: bool
) -> None:
    history = sql.Identifier(schema, _HISTORY)
    if not await table_exists(connection, history):
        if not create:
            raise ValueError("PostgreSQL integer key history is missing")
        await connection.execute(
            sql.SQL(
                "CREATE TABLE {} (table_name TEXT PRIMARY KEY, "
                "field_name TEXT NOT NULL, highest BIGINT NOT NULL CHECK (highest >= 0))"
            ).format(history)
        )
    for table, field in NON_REUSING_KEYS:
        cursor = await connection.execute(
            sql.SQL("SELECT field_name FROM {} WHERE table_name = %s").format(history),
            (table,),
        )
        registered = await cursor.fetchone()
        if registered == {"field_name": field}:
            continue
        if (
            registered is not None
            or not create
            or await table_exists(connection, sql.Identifier(schema, table))
        ):
            raise ValueError(
                f"PostgreSQL table {table!r} requires an explicit migration to enable non-reusing keys"
            )
        await connection.execute(
            sql.SQL(
                "INSERT INTO {} (table_name, field_name, highest) VALUES (%s, %s, 0)"
            ).format(history),
            (table, field),
        )


async def validate_legacy_grant_indexes(connection: AsyncConnection[DictRow], schema: str) -> None:
    for index in _INDEXES:
        if index.table in LEGACY_KEYS:
            await ensure_index(connection, schema, index, method="btree", create=False)


async def ensure_baseline(
    connection: AsyncConnection[DictRow], schema: str, *, create: bool
) -> None:
    await _ensure_key_history(connection, schema, create=create)
    for name, definition in TABLE_DEFINITIONS:
        if not create and name in RETIRED_GRANT_TABLES:
            continue
        if not create:
            name = SDK_TABLES.get(name, name)
        if await table_exists(connection, sql.Identifier(schema, name)):
            continue
        if not create:
            raise ValueError(f"PostgreSQL application table {name!r} is missing")
        await connection.execute(create_table(schema, name, definition))
    if create:
        await check_grant_key(
            connection, schema, "explicit_group_grants",
            ["group_instance_id", "resource_kind", "resource_key", "action"],
        )
    for index in _INDEXES:
        if not create and index.table in LEGACY_KEYS:
            continue
        await ensure_index(connection, schema, index, method="btree", create=create)
    for check in _CHECKS:
        if not create and check.name == "__umbod_description_kind":
            check = _Check(check.name, check.table, SDK_DESCRIPTION_KIND)
        await _ensure_check(connection, schema, check, create=create)
