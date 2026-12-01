from uuid import uuid4

from aiosqlite import Connection

from umbod.core.groups.stores.schema import GROUP_TABLE
from umbod.infrastructure.persistence.sqlite.compiler import SQLiteCompiler
from umbod.infrastructure.persistence.sqlite.current_schema import ensure_capability_description_overrides_table
from umbod.infrastructure.persistence.sqlite.value_mapping import SQLiteValueMapper


async def upgrade_legacy_schema(connection: Connection) -> None:
    await _upgrade_capability_description_overrides(connection)
    await _upgrade_group_catalogue(connection)
    await _upgrade_agent_credentials(connection)


async def backfill_group_instance_reservations(connection: Connection) -> None:
    await connection.execute(
        "INSERT OR IGNORE INTO mcp_permission_group_instance_reservations (instance_id) "
        "SELECT instance_id FROM mcp_permission_groups"
    )


async def _upgrade_agent_credentials(connection: Connection) -> None:
    async with connection.execute("PRAGMA table_info(agent_credentials)") as cursor:
        columns = {row["name"] for row in await cursor.fetchall()}
    if "removed" not in columns:
        await connection.execute(
            "ALTER TABLE agent_credentials ADD COLUMN removed INTEGER NOT NULL "
            "DEFAULT 0 CHECK (removed IN (0, 1))"
        )


async def _upgrade_capability_description_overrides(connection: Connection) -> None:
    async with connection.execute(
        "SELECT sql FROM sqlite_schema WHERE type = 'table' "
        "AND name = 'connector_capability_description_overrides'"
    ) as cursor:
        table = await cursor.fetchone()
    if table is None or "'portable'" in table["sql"]:
        return
    await connection.execute(
        "ALTER TABLE connector_capability_description_overrides "
        "RENAME TO connector_capability_description_overrides_legacy"
    )
    await ensure_capability_description_overrides_table(connection)
    await connection.execute(
        "INSERT INTO connector_capability_description_overrides "
        "(connector_id, connector_kind, state, description, revision) "
        "SELECT connector_id, connector_kind, state, description, revision "
        "FROM connector_capability_description_overrides_legacy"
    )
    await connection.execute("DROP TABLE connector_capability_description_overrides_legacy")


async def _upgrade_group_catalogue(connection: Connection) -> None:
    async with connection.execute("PRAGMA table_info(mcp_permission_groups)") as cursor:
        columns = {row["name"] for row in await cursor.fetchall()}
    if "label" not in columns:
        await connection.execute(
            "ALTER TABLE mcp_permission_groups ADD COLUMN label TEXT NOT NULL DEFAULT ''"
        )
        await connection.execute("UPDATE mcp_permission_groups SET label = group_id")
    if "description" not in columns:
        await connection.execute(
            "ALTER TABLE mcp_permission_groups ADD COLUMN description TEXT NOT NULL DEFAULT ''"
        )
    if "revision" not in columns:
        await connection.execute(
            "ALTER TABLE mcp_permission_groups ADD COLUMN revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0)"
        )
    if "instance_id" not in columns:
        await _backfill_group_instances(connection)


async def _backfill_group_instances(connection: Connection) -> None:
    await connection.execute(
        "ALTER TABLE mcp_permission_groups RENAME TO mcp_permission_groups_legacy"
    )
    create_groups = SQLiteCompiler(SQLiteValueMapper()).create_table(GROUP_TABLE)
    await connection.execute(create_groups.statement, create_groups.parameters)
    async with connection.execute(
        "SELECT group_id, label, description, revision FROM mcp_permission_groups_legacy"
    ) as cursor:
        rows = await cursor.fetchall()
    await connection.executemany(
        "INSERT INTO mcp_permission_groups (group_id, label, description, revision, instance_id) "
        "VALUES (?, ?, ?, ?, ?)",
        ((*row, uuid4().hex) for row in rows),
    )
    await connection.execute("DROP TABLE mcp_permission_groups_legacy")
