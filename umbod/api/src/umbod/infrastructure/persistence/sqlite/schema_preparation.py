import asyncio

from aiosqlite import Connection

from umbod.core.filesystem.stores.namespaces import adopt_existing_homes
from umbod.infrastructure.persistence.group_reconciliation import (
    reconcile_group_catalogue,
)
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.migrations.agent_identities import upgraded_agent_metadata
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
from umbod.infrastructure.persistence.sqlite.skill_grants import migrate_skill_grants
from umbod.infrastructure.persistence.sqlite.grant_targets import (
    RESOURCE_INDEX,
    SCOPE_INDEX,
    migrate_grant_scopes,
    migrate_grant_targets,
    validate_grant_tables,
)
from umbod.infrastructure.persistence.sqlite.sdk_connectors import migrate_sdk_connectors


_SCHEMA_PREPARATION_LOCK = asyncio.Lock()
SQLITE_REVISIONS: tuple[Revision, ...] = (
    Revision(version=1, name="sqlite_application_baseline"),
    Revision(version=2, name="sqlite_filesystem_parent_name"),
    Revision(version=3, name="sqlite_subscription_grants"),
    Revision(version=4, name="sqlite_skill_source_setups"),
    Revision(version=5, name="sqlite_personal_tool_catalogue"),
    Revision(version=6, name="sqlite_connector_deletion_reviews"),
    Revision(version=7, name="sqlite_administrator_action_reviews"),
    Revision(version=8, name="sqlite_installed_connectors"),
    Revision(version=9, name="sqlite_capability_grant_ids"),
    Revision(version=10, name="sqlite_sdk_connectors"),
    Revision(version=11, name="sqlite_messaging_webhooks"),
    Revision(version=12, name="sqlite_filesystem_directory_boundaries"),
    Revision(version=13, name="sqlite_agent_identities"),
    Revision(version=14, name="sqlite_grant_targets"),
    Revision(version=15, name="sqlite_skill_grants"),
    Revision(version=16, name="sqlite_grant_scopes"),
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


V5_PERSONAL_TOOL_CATALOGUE = (
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_tool_catalogue" ('
    '"connector_id" TEXT NOT NULL, "namespace" TEXT NOT NULL, '
    '"configuration_revision" TEXT NOT NULL, "endpoint_digest" TEXT NOT NULL, '
    '"fingerprint" TEXT NOT NULL, "document" TEXT NOT NULL, '
    'PRIMARY KEY ("connector_id", "namespace", "configuration_revision", "endpoint_digest", "fingerprint"))'
)


V5_DATA_MIGRATIONS = (
    'CREATE TABLE IF NOT EXISTS "data_migrations" ('
    '"migration_id" TEXT NOT NULL, "completed_at" TEXT NOT NULL, PRIMARY KEY ("migration_id"))'
)


V6_CONNECTOR_DELETION_REVIEWS = (
    'CREATE TABLE IF NOT EXISTS "connector_deletion_reviews" ('
    '"interaction_id" TEXT NOT NULL, "payload" TEXT NOT NULL, '
    '"expires_at" INTEGER NOT NULL, "connector_id" TEXT NOT NULL, PRIMARY KEY ("interaction_id"))'
)
_REVIEW_CONNECTOR = BaselineIndex(
    "connector_deletion_reviews_connector_idx", "connector_deletion_reviews", ("connector_id",), False
)


async def _create_connector_deletion_reviews(connection: Connection) -> None:
    await connection.execute(V6_CONNECTOR_DELETION_REVIEWS)
    await connection.execute(_REVIEW_CONNECTOR.statement)


_REVIEW_TARGET = BaselineIndex(
    "administrator_action_reviews_target_idx", "administrator_action_reviews", ("target_key",), False
)


V8_INSTALLED_CONNECTORS = (
    'CREATE TABLE IF NOT EXISTS "portable_installed_fence" ('
    '"singleton" TEXT NOT NULL, "generation" INTEGER NOT NULL, "selection_sha256" TEXT NOT NULL, '
    '"snapshot_sha256" TEXT NOT NULL, PRIMARY KEY ("singleton"))',
    'CREATE TABLE IF NOT EXISTS "portable_installed_connectors" ('
    '"name" TEXT NOT NULL, "directory" TEXT NOT NULL, "draft_id" TEXT NOT NULL, "connector_id" TEXT NOT NULL, '
    '"generation" INTEGER NOT NULL, "selected" INTEGER NOT NULL, "status" TEXT NOT NULL, '
    '"candidate_id" TEXT NOT NULL, "candidate_sha256" TEXT NOT NULL, PRIMARY KEY ("name", "directory"))',
)


_WEBHOOK_EXPIRY = BaselineIndex(
    "messaging_webhooks_expiry_idx", "messaging_webhooks", ("expires_us",), False
)


V11_WEBHOOKS = (
    'CREATE TABLE IF NOT EXISTS "messaging_webhooks" ('
    '"address" TEXT NOT NULL, "expires_us" INTEGER NOT NULL, '
    '"ciphertext" TEXT NOT NULL, PRIMARY KEY ("address"))'
)


V12_BOUNDARIES = (
    'CREATE TABLE IF NOT EXISTS "filesystem_directory_boundaries" ('
    '"node_id" TEXT NOT NULL, "inheritance" TEXT NOT NULL, PRIMARY KEY ("node_id"))'
)


V13_AGENT_GRANTS = (
    'CREATE TABLE "agent_connector_grants" ('
    '"agent_id" TEXT NOT NULL, "revision" INTEGER NOT NULL, '
    '"direct" TEXT NOT NULL, PRIMARY KEY ("agent_id"))'
)


async def _migrate_agents(connection: Connection) -> None:
    await connection.execute(V13_AGENT_GRANTS)
    async with connection.execute(
        "SELECT agent_id, metadata, group_instance_id, digest, removed FROM agent_credentials"
    ) as cursor:
        rows = await cursor.fetchall()
    for row in rows:
        metadata = upgraded_agent_metadata(**row)
        updated = await connection.execute(
            "UPDATE agent_credentials SET metadata = ? WHERE agent_id = ?",
            (metadata, row["agent_id"]),
        )
        if updated.rowcount != 1:
            raise PersistenceStartupError("Incomplete agent identity migration")
    await connection.execute(
        "INSERT OR IGNORE INTO mcp_permission_group_instance_reservations (instance_id) "
        "SELECT group_instance_id FROM agent_credentials"
    )
    await connection.execute("ALTER TABLE agent_credentials DROP COLUMN group_instance_id")


async def _create_boundaries(connection: Connection) -> None:
    await connection.execute(V12_BOUNDARIES)


async def _create_webhooks(connection: Connection) -> None:
    await connection.execute(V11_WEBHOOKS)
    await connection.execute(_WEBHOOK_EXPIRY.statement)


async def _add_grant_ids(connection: Connection) -> None:
    await connection.execute("ALTER TABLE mcp_group_capability_permissions ADD COLUMN grant_id TEXT NOT NULL DEFAULT ''")
    await connection.execute("UPDATE mcp_group_capability_permissions SET grant_id = lower(hex(randomblob(16)))")


async def _create_installed_connectors(connection: Connection) -> None:
    for statement in V8_INSTALLED_CONNECTORS:
        await connection.execute(statement)


async def _migrate_action_reviews(connection: Connection) -> None:
    await connection.execute("ALTER TABLE connector_deletion_reviews RENAME TO administrator_action_reviews")
    await connection.execute("ALTER TABLE administrator_action_reviews RENAME COLUMN connector_id TO target_key")
    await connection.execute("DROP INDEX connector_deletion_reviews_connector_idx")
    await connection.execute(_REVIEW_TARGET.statement)


async def _create_personal_tool_catalogue(connection: Connection) -> None:
    await connection.execute(V5_PERSONAL_TOOL_CATALOGUE)
    await connection.execute(V5_DATA_MIGRATIONS)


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


def sqlite_migrations(connection: Connection) -> tuple[Migration, ...]:
    baseline, filesystem_lookup, subscriptions, setups, catalogue, reviews, actions, installed, grant_ids, sdk, webhooks, boundaries, agents, targets, skills, scopes = SQLITE_REVISIONS
    return (
        Migration(baseline, lambda: _establish_baseline(connection)),
        Migration(
            filesystem_lookup, lambda: _index_filesystem_nodes(connection)
        ),
        Migration(
            subscriptions, lambda: _create_subscription_grants(connection)
        ),
        Migration(setups, lambda: _create_skill_source_setups(connection)),
        Migration(catalogue, lambda: _create_personal_tool_catalogue(connection)),
        Migration(reviews, lambda: _create_connector_deletion_reviews(connection)),
        Migration(actions, lambda: _migrate_action_reviews(connection)),
        Migration(installed, lambda: _create_installed_connectors(connection)),
        Migration(grant_ids, lambda: _add_grant_ids(connection)),
        Migration(sdk, lambda: migrate_sdk_connectors(connection)),
        Migration(webhooks, lambda: _create_webhooks(connection)),
        Migration(boundaries, lambda: _create_boundaries(connection)),
        Migration(agents, lambda: _migrate_agents(connection)),
        Migration(targets, lambda: migrate_grant_targets(connection)),
        Migration(skills, lambda: migrate_skill_grants(connection)),
        Migration(scopes, lambda: migrate_grant_scopes(connection)),
    )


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
            applied = await apply_migrations(SQLiteMigrationHistory(connection), sqlite_migrations(connection))
            indexes = tuple(index for index in V1_INDEXES if index.table != "explicit_group_grants")
            await validate_current_schema(
                connection, (*indexes, RESOURCE_INDEX, SCOPE_INDEX, V2_FILESYSTEM_PARENT_NAME, _SETUP_KEY, _REVIEW_TARGET, _WEBHOOK_EXPIRY)
            )
            await validate_grant_tables(connection, revision=16)
            await backfill_group_instance_reservations(connection)
        return applied
