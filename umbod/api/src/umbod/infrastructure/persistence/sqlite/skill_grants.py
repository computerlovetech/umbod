from aiosqlite import Connection

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.migrations.grant_targets import (
    GRANT_TABLES,
    GrantTable,
)
from umbod.infrastructure.persistence.migrations.skill_grants import (
    LEGACY_SKILL_KEY,
    LEGACY_SKILLS,
    upgraded_skill_grants,
    verify_skill_grants,
)

from .current_schema import check_primary_key, validate_indexes
from .grant_targets import RESOURCE_INDEX, current_grant_ddl, validate_grant_tables


async def _rebuild(connection: Connection, table: GrantTable) -> None:
    name = table.name
    replacement = f"{name}_v15"
    await connection.execute(
        current_grant_ddl(table).replace(f'"{name}"', f'"{replacement}"')
    )
    await connection.execute(f'INSERT INTO "{replacement}" SELECT * FROM "{name}"')
    async with connection.execute(
        f'SELECT * FROM "{name}" EXCEPT SELECT * FROM "{replacement}" LIMIT 1'
    ) as cursor:
        if await cursor.fetchone():
            raise PersistenceStartupError("Incomplete SQLite grant table rebuild")
    await connection.execute(f'DROP TABLE "{name}"')
    await connection.execute(f'ALTER TABLE "{replacement}" RENAME TO "{name}"')


async def migrate_skill_grants(connection: Connection) -> None:
    await check_primary_key(connection, LEGACY_SKILLS, LEGACY_SKILL_KEY)
    await validate_indexes(connection, (RESOURCE_INDEX,))
    await validate_grant_tables(connection, revision=14)
    async with connection.execute(
        "SELECT g.*, m.instance_id FROM skill_group_grants g "
        "LEFT JOIN mcp_permission_groups m ON m.instance_id = g.group_instance_id"
    ) as cursor:
        legacy = [dict(row) for row in await cursor.fetchall()]
    async with connection.execute(
        "SELECT p.source_id, p.snapshot FROM skill_published_snapshots p "
        "JOIN skill_sources s ON s.id = p.source_id "
        "WHERE EXISTS (SELECT 1 FROM skill_group_grants g WHERE g.source_id = p.source_id)"
    ) as cursor:
        rows = upgraded_skill_grants(
            legacy, (dict(row) for row in await cursor.fetchall())
        )
    for table in GRANT_TABLES:
        await _rebuild(connection, table)
    await connection.execute(RESOURCE_INDEX.statement)
    await connection.executemany(
        "INSERT INTO explicit_grants VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        rows,
    )
    async with connection.execute(
        "SELECT * FROM explicit_grants WHERE resource_kind IN ('skill', 'domain_opt_in')"
    ) as cursor:
        verify_skill_grants(rows, [tuple(row) for row in await cursor.fetchall()])
    await connection.execute("DROP TABLE skill_group_grants")
