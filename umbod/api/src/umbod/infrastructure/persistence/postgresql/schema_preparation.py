from functools import partial

from umbod.core.filesystem.stores.namespaces import adopt_existing_homes
from umbod.infrastructure.persistence.group_reconciliation import (
    reconcile_group_catalogue,
)
from umbod.infrastructure.persistence.migrations import (
    Migration,
    Revision,
    apply_migrations,
)
from umbod.infrastructure.persistence.schema_preparation import (
    validate_application_columns,
)
from umbod.infrastructure.persistence.postgresql.baseline import (
    ApplicationIndex,
    ensure_baseline,
    ensure_index,
)
from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase
from umbod.infrastructure.persistence.postgresql.migrations import (
    PostgreSQLMigrationHistory,
)

POSTGRESQL_REVISIONS: tuple[Revision, ...] = (
    Revision(version=1, name="postgresql_application_baseline"),
    Revision(version=2, name="postgresql_filesystem_parent_hash"),
)
_FILESYSTEM_PARENT_HASH = ApplicationIndex(
    "__umbod_filesystem_parent_hash", "filesystem_nodes", ("parent_id",), False
)


async def migrate_postgresql_schema(
    database: PostgreSQLDatabase, schema: str
) -> tuple[Revision, ...]:
    async with database.schema_connection() as connection:
        baseline, filesystem_lookup = POSTGRESQL_REVISIONS
        migrations = (
            Migration(
                baseline, partial(ensure_baseline, connection, schema, create=True)
            ),
            Migration(
                filesystem_lookup,
                partial(
                    ensure_index,
                    connection,
                    schema,
                    _FILESYSTEM_PARENT_HASH,
                    method="hash",
                    create=True,
                ),
            ),
        )
        applied = await apply_migrations(
            PostgreSQLMigrationHistory(connection, schema), migrations
        )
        if baseline not in applied:
            await ensure_baseline(connection, schema, create=False)
        if filesystem_lookup not in applied:
            await ensure_index(
                connection, schema, _FILESYSTEM_PARENT_HASH, method="hash", create=False
            )
        cursor = await connection.execute(
            "SELECT c.relname, a.attname FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid "
            "WHERE n.nspname = %s AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped",
            (schema,),
        )
        validate_application_columns(
            {(row["relname"], row["attname"]) for row in await cursor.fetchall()}
        )
    return applied


async def prepare_postgresql_application_schema(
    database: PostgreSQLDatabase, schema: str
) -> None:
    await migrate_postgresql_schema(database, schema)
    await reconcile_group_catalogue(database)
    await adopt_existing_homes(database)
