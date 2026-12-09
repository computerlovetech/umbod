from dataclasses import dataclass

from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

from umbod.core.filesystem.stores.namespaces import adopt_existing_homes
from umbod.core.group_grants.schema import GROUP_GRANT_TABLE
from umbod.infrastructure.persistence.group_reconciliation import (
    reconcile_group_catalogue,
)
from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase
from umbod.infrastructure.persistence.schema_preparation import (
    APPLICATION_PERSISTENCE_TABLES,
)


@dataclass(frozen=True)
class _Index:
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
    _Index(
        "__umbod_filesystem_namespace_root",
        "filesystem_namespaces",
        ("root_node_id",),
        True,
    ),
    _Index("__umbod_usage_day", "personal_usage_events", ("day",), False),
    _Index(
        "__umbod_usage_owner_day", "personal_usage_events", ("owner_id", "day"), False
    ),
    _Index("__umbod_usage_daily_day", "personal_usage_daily", ("day",), False),
    _Index(
        "__umbod_usage_tool_daily_day", "personal_usage_tool_daily", ("day",), False
    ),
    _Index(
        "__umbod_downstream_public_path",
        "downstream_mcp_connector_definitions",
        ("public_path",),
        True,
    ),
    _Index(
        "__umbod_event_type_sequence",
        "messaging_events",
        ("event_type", "sequence"),
        False,
    ),
    _Index(
        "__umbod_permission_group_instance",
        "mcp_permission_groups",
        ("instance_id",),
        True,
    ),
    _Index(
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
        "(connector_kind = ANY (ARRAY['native'::text, 'downstream_mcp'::text, 'openapi'::text, 'portable'::text]))",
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


async def _ensure_index(
    connection: AsyncConnection[DictRow], schema: str, index: _Index
) -> None:
    relation = sql.Identifier(schema, index.table)
    columns = sql.SQL(", ").join(sql.Identifier(column) for column in index.columns)
    async with connection.cursor() as cursor:
        await cursor.execute(
            "SELECT i.indisvalid AND i.indisready AND i.indisunique = %s "
            "AND i.indrelid = pg_catalog.to_regclass(%s) "
            "AND i.indexprs IS NULL AND i.indpred IS NULL AND i.indnkeyatts = i.indnatts "
            "AND am.amname = 'btree' "
            "AND ARRAY(SELECT pg_catalog.pg_get_indexdef(i.indexrelid, number, false) "
            "FROM generate_series(1, i.indnatts) AS number ORDER BY number) = %s::text[] AS matches "
            "FROM pg_catalog.pg_class c LEFT JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid "
            "LEFT JOIN pg_catalog.pg_am am ON am.oid = c.relam "
            "WHERE c.oid = pg_catalog.to_regclass(%s)",
            (
                index.unique,
                relation.as_string(connection),
                list(index.columns),
                sql.Identifier(schema, index.name).as_string(connection),
            ),
        )
        existing = await cursor.fetchone()
        if existing is None:
            await cursor.execute(
                sql.SQL("CREATE {}INDEX {} ON {} ({})").format(
                    sql.SQL("UNIQUE ") if index.unique else sql.SQL(""),
                    sql.Identifier(index.name),
                    relation,
                    columns,
                )
            )
        elif existing != {"matches": True}:
            raise ValueError(
                f"PostgreSQL application index {index.name} has an incompatible definition"
            )


async def _ensure_check(
    connection: AsyncConnection[DictRow], schema: str, check: _Check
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
        if existing is None:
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


async def _check_explicit_group_grant_key(
    connection: AsyncConnection[DictRow], schema: str
) -> None:
    relation = sql.Identifier(schema, GROUP_GRANT_TABLE.name).as_string(connection)
    columns = [field.name for field in GROUP_GRANT_TABLE.key_codec.fields]
    async with connection.cursor() as cursor:
        await cursor.execute(
            "SELECT ARRAY(SELECT pg_catalog.pg_get_indexdef(i.indexrelid, number, false) "
            "FROM generate_series(1, i.indnkeyatts) AS number ORDER BY number) AS columns "
            "FROM pg_catalog.pg_index i WHERE i.indrelid = pg_catalog.to_regclass(%s) "
            "AND i.indisprimary AND i.indisvalid AND i.indisready AND i.indimmediate",
            (relation,),
        )
        if await cursor.fetchone() != {"columns": columns}:
            raise ValueError("PostgreSQL explicit group grant table has an incompatible primary key")


async def prepare_postgresql_application_schema(
    database: PostgreSQLDatabase, schema: str
) -> None:
    await database.ensure_schema(APPLICATION_PERSISTENCE_TABLES)
    async with database.schema_connection() as connection:
        await _check_explicit_group_grant_key(connection, schema)
        for index in _INDEXES:
            await _ensure_index(connection, schema, index)
        for check in _CHECKS:
            await _ensure_check(connection, schema, check)
    await reconcile_group_catalogue(database)
    await adopt_existing_homes(database)
