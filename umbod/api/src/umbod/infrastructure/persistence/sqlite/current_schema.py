from aiosqlite import Connection

from umbod.core.group_grants.schema import GROUP_GRANT_TABLE
from umbod.core.persistence.runtime import PersistenceStartupError


_CREATE_CAPABILITY_DESCRIPTION_OVERRIDES = """CREATE TABLE IF NOT EXISTS connector_capability_description_overrides (
    connector_id TEXT PRIMARY KEY NOT NULL,
    connector_kind TEXT NOT NULL CHECK (connector_kind IN ('native', 'downstream_mcp', 'openapi', 'portable')),
    state TEXT NOT NULL CHECK (state IN ('system', 'overridden')),
    description TEXT,
    revision INTEGER NOT NULL CHECK (revision > 0),
    CHECK ((state = 'system' AND description IS NULL) OR (state = 'overridden' AND description IS NOT NULL AND length(trim(description)) BETWEEN 1 AND 300))
)"""
_CURRENT_SCHEMA_STATEMENTS = (
    "CREATE UNIQUE INDEX IF NOT EXISTS filesystem_namespaces_root_uq ON filesystem_namespaces(root_node_id)",
    "CREATE INDEX IF NOT EXISTS personal_usage_events_day_idx ON personal_usage_events(day)",
    "CREATE INDEX IF NOT EXISTS personal_usage_events_owner_day_idx ON personal_usage_events(owner_id, day)",
    "CREATE INDEX IF NOT EXISTS personal_usage_daily_day_idx ON personal_usage_daily(day)",
    "CREATE INDEX IF NOT EXISTS personal_usage_tool_daily_day_idx ON personal_usage_tool_daily(day)",
    "CREATE TABLE IF NOT EXISTS messaging_checkpoints (consumer_id TEXT PRIMARY KEY, sequence INTEGER NOT NULL CHECK(sequence >= 0))",
    "CREATE UNIQUE INDEX IF NOT EXISTS downstream_mcp_connector_definitions_public_path_uq ON downstream_mcp_connector_definitions(public_path)",
    "CREATE INDEX IF NOT EXISTS messaging_events_type_sequence_idx ON messaging_events(event_type, sequence)",
    "CREATE UNIQUE INDEX IF NOT EXISTS mcp_permission_groups_instance_id_uq ON mcp_permission_groups(instance_id)",
    "CREATE INDEX IF NOT EXISTS explicit_group_grants_resource_idx ON explicit_group_grants(resource_kind, resource_key)",
)


async def ensure_capability_description_overrides_table(connection: Connection) -> None:
    await connection.execute(_CREATE_CAPABILITY_DESCRIPTION_OVERRIDES)


async def _check_explicit_group_grant_key(connection: Connection) -> None:
    async with connection.execute(
        "SELECT name FROM pragma_table_info(?) WHERE pk > 0 ORDER BY pk", (GROUP_GRANT_TABLE.name,)
    ) as cursor:
        columns = tuple(row[0] for row in await cursor.fetchall())
    if columns != tuple(field.name for field in GROUP_GRANT_TABLE.key_codec.fields):
        raise PersistenceStartupError("SQLite explicit group grant table has an incompatible primary key")


async def ensure_current_schema_objects(connection: Connection) -> None:
    await _check_explicit_group_grant_key(connection)
    await ensure_capability_description_overrides_table(connection)
    for statement in _CURRENT_SCHEMA_STATEMENTS:
        await connection.execute(statement)
