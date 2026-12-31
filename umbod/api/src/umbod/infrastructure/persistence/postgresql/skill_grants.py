from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

from umbod.infrastructure.persistence.migrations.grant_targets import (
    EXPLICIT,
    GRANT_TABLES,
)
from umbod.infrastructure.persistence.migrations.skill_grants import (
    LEGACY_SKILL_KEY,
    LEGACY_SKILLS,
    upgraded_skill_grants,
    verify_skill_grants,
)

from .baseline import check_grant_key
from .grant_targets import validate_grant_tables


async def migrate_skill_grants(
    connection: AsyncConnection[DictRow], schema: str
) -> None:
    await check_grant_key(connection, schema, LEGACY_SKILLS, list(LEGACY_SKILL_KEY))
    await validate_grant_tables(connection, schema, revision=14)
    legacy = sql.Identifier(schema, LEGACY_SKILLS)
    explicit = sql.Identifier(schema, EXPLICIT.name)
    grants = await connection.execute(
        sql.SQL(
            "SELECT g.*, m.instance_id FROM {} g "
            "LEFT JOIN {} m ON m.instance_id = g.group_instance_id"
        ).format(legacy, sql.Identifier(schema, "mcp_permission_groups"))
    )
    publications = await connection.execute(
        sql.SQL(
            "SELECT p.source_id, p.snapshot FROM {} p JOIN {} s ON s.id = p.source_id "
            "WHERE EXISTS (SELECT 1 FROM {} g WHERE g.source_id = p.source_id)"
        ).format(
            sql.Identifier(schema, "skill_published_snapshots"),
            sql.Identifier(schema, "skill_sources"),
            legacy,
        )
    )
    rows = upgraded_skill_grants(await grants.fetchall(), await publications.fetchall())
    for table in GRANT_TABLES:
        await connection.execute(
            sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                sql.Identifier(schema, table.name),
                sql.Identifier(f"{table.name}_target_kind_check"),
            )
        )
    async with connection.cursor() as cursor:
        await cursor.executemany(
            sql.SQL(
                "INSERT INTO {} (target_kind, target_id, resource_kind, resource_key, action) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
            ).format(explicit),
            rows,
        )
        await cursor.execute(
            sql.SQL(
                "SELECT target_kind, target_id, resource_kind, resource_key, action FROM {} "
                "WHERE resource_kind IN ('skill', 'domain_opt_in')"
            ).format(explicit)
        )
        verify_skill_grants(
            rows, [tuple(row.values()) for row in await cursor.fetchall()]
        )
    await connection.execute(sql.SQL("DROP TABLE {}").format(legacy))
