import asyncio

from aiosqlite import Connection

from umbod.core.filesystem.stores.namespaces import adopt_existing_homes
from umbod.infrastructure.persistence.group_reconciliation import (
    reconcile_group_catalogue,
)
from umbod.infrastructure.persistence.migrations import (
    Migration,
    Revision,
    apply_migrations,
)
from umbod.infrastructure.persistence.sqlite.baseline import (
    BaselineIndex,
    V1_INDEXES,
    V1_TABLES,
)
from umbod.infrastructure.persistence.sqlite.current_schema import (
    validate_current_schema,
)
from umbod.infrastructure.persistence.sqlite.database import SQLiteDatabase
from umbod.infrastructure.persistence.sqlite.legacy_schema import (
    backfill_group_instance_reservations,
    upgrade_legacy_schema,
)
from umbod.infrastructure.persistence.sqlite.migrations import SQLiteMigrationHistory


_SCHEMA_PREPARATION_LOCK = asyncio.Lock()
SQLITE_REVISIONS: tuple[Revision, ...] = (
    Revision(version=1, name="sqlite_application_baseline"),
    Revision(version=2, name="sqlite_filesystem_parent_name"),
    Revision(version=3, name="sqlite_subscription_grants"),
    Revision(version=4, name="sqlite_skill_source_setups"),
)


V2_FILESYSTEM_PARENT_NAME = BaselineIndex(
    "filesystem_nodes_parent_name_idx", "filesystem_nodes", ("parent_id", "name"), False
)


V3_SUBSCRIPTION_GRANTS = (
    'CREATE TABLE IF NOT EXISTS "messaging_subscription_grants" ('
    '"publisher_issuer" TEXT NOT NULL, "publisher_subject" TEXT NOT NULL, '
    '"recipient_issuer" TEXT NOT NULL, "recipient_subject" TEXT NOT NULL, '
    'PRIMARY KEY ("publisher_issuer", "publisher_subject", "recipient_issuer", "recipient_subject"))'
)


V4_SKILL_SOURCE_SETUPS = (
    'CREATE TABLE IF NOT EXISTS "skill_source_setups" ('
    '"setup_id" TEXT NOT NULL, '
    '"idempotency_key" TEXT NOT NULL, "purge_at" INTEGER NOT NULL, "record" TEXT NOT NULL, PRIMARY KEY ("setup_id"))'
)
_SETUP_KEY = BaselineIndex(
    "skill_source_setups_key_uq", "skill_source_setups", ("idempotency_key",), True
)


async def _create_skill_source_setups(connection: Connection) -> None:
    await connection.execute(V4_SKILL_SOURCE_SETUPS)
    await connection.execute(_SETUP_KEY.statement)


async def _create_subscription_grants(connection: Connection) -> None:
    await connection.execute(V3_SUBSCRIPTION_GRANTS)


async def _index_filesystem_nodes(connection: Connection) -> None:
    await connection.execute(V2_FILESYSTEM_PARENT_NAME.statement)


async def _establish_baseline(connection: Connection) -> None:
    for statement in V1_TABLES:
        await connection.execute(statement)
    await upgrade_legacy_schema(connection)
    for index in V1_INDEXES:
        await connection.execute(index.statement)


class SQLiteCurrentSchemaPreparation:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    async def execute(self) -> None:
        async with _SCHEMA_PREPARATION_LOCK:
            await self._migrate_locked()
            await reconcile_group_catalogue(self._database)
            await adopt_existing_homes(self._database)

    async def migrate(self) -> tuple[Revision, ...]:
        async with _SCHEMA_PREPARATION_LOCK:
            return await self._migrate_locked()

    async def _migrate_locked(self) -> tuple[Revision, ...]:
        async with self._database.schema_connection() as connection:
            baseline, filesystem_lookup, subscriptions, setups = SQLITE_REVISIONS
            applied = await apply_migrations(
                SQLiteMigrationHistory(connection),
                (
                    Migration(baseline, lambda: _establish_baseline(connection)),
                    Migration(
                        filesystem_lookup, lambda: _index_filesystem_nodes(connection)
                    ),
                    Migration(
                        subscriptions, lambda: _create_subscription_grants(connection)
                    ),
                    Migration(setups, lambda: _create_skill_source_setups(connection)),
                ),
            )
            await validate_current_schema(
                connection, (*V1_INDEXES, V2_FILESYSTEM_PARENT_NAME, _SETUP_KEY)
            )
            await backfill_group_instance_reservations(connection)
        return applied
