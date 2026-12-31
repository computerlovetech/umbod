from uuid import uuid4

from aiosqlite import Connection

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.sqlite.baseline import (
    CREATE_CAPABILITY_DESCRIPTION_OVERRIDES,
    CREATE_GROUPS,
)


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
    await connection.execute(CREATE_CAPABILITY_DESCRIPTION_OVERRIDES)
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
    await connection.execute(CREATE_GROUPS)
    async with connection.execute(
        "SELECT group_id, label, description, revision FROM mcp_permission_groups_legacy"
    ) as cursor:
        rows = await cursor.fetchall()
    async with connection.execute(
        "SELECT instance_id FROM mcp_permission_group_instance_reservations "
        "UNION SELECT group_instance_id FROM agent_credentials"
    ) as cursor:
        reserved = {item[0] for item in await cursor.fetchall()}
    replacements = [(*row, uuid4().hex) for row in rows]
    if any(row[-1] in reserved for row in replacements):
        raise PersistenceStartupError("Cannot reuse a legacy group instance")
    await connection.executemany(
        "INSERT INTO mcp_permission_groups (group_id, label, description, revision, instance_id) "
        "VALUES (?, ?, ?, ?, ?)",
        replacements,
    )
    await connection.execute("DROP TABLE mcp_permission_groups_legacy")
