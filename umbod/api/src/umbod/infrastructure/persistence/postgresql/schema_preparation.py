from functools import partial

from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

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
from umbod.infrastructure.persistence.schema_preparation import (
    validate_application_columns,
)
from umbod.infrastructure.persistence.postgresql.baseline import (
    ApplicationIndex,
    check_grant_key,
    ensure_baseline,
    ensure_index,
)
from umbod.infrastructure.persistence.postgresql.baseline_ddl import create_table
from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase
from umbod.infrastructure.persistence.postgresql.skill_grants import migrate_skill_grants
from umbod.infrastructure.persistence.postgresql.grant_targets import (
    migrate_grant_scopes,
    migrate_grant_targets,
    validate_grant_tables,
)
from umbod.infrastructure.persistence.postgresql.sdk_connectors import migrate_sdk_connectors
from umbod.infrastructure.persistence.postgresql.migrations import (
    PostgreSQLMigrationHistory,
)

POSTGRESQL_REVISIONS: tuple[Revision, ...] = (
    Revision(version=1, name="postgresql_application_baseline"),
    Revision(version=2, name="postgresql_filesystem_parent_hash"),
    Revision(version=3, name="postgresql_subscription_grants"),
    Revision(version=4, name="postgresql_skill_source_setups"),
    Revision(version=5, name="postgresql_personal_tool_catalogue"),
    Revision(version=6, name="postgresql_connector_deletion_reviews"),
    Revision(version=7, name="postgresql_administrator_action_reviews"),
    Revision(version=8, name="postgresql_installed_connectors"),
    Revision(version=9, name="postgresql_capability_grant_ids"),
    Revision(version=10, name="postgresql_sdk_connectors"),
    Revision(version=11, name="postgresql_messaging_webhooks"),
    Revision(version=12, name="postgresql_filesystem_directory_boundaries"),
    Revision(version=13, name="postgresql_agent_identities"),
    Revision(version=14, name="postgresql_grant_targets"),
    Revision(version=15, name="postgresql_skill_grants"),
    Revision(version=16, name="postgresql_grant_scopes"),
)
_FILESYSTEM_PARENT_HASH = ApplicationIndex(
    "__umbod_filesystem_parent_hash", "filesystem_nodes", ("parent_id",), False
)


V3_SUBSCRIPTION_GRANTS = (
    "messaging_subscription_grants",
    sql.SQL(
        '"publisher_issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"publisher_subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"recipient_issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"recipient_subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_a4752acae98d9e8c14692a02cf17659c" '
        'PRIMARY KEY ("publisher_issuer", "publisher_subject", "recipient_issuer", "recipient_subject")'
    ),
)


V4_SKILL_SOURCE_SETUPS = (
    "skill_source_setups",
    sql.SQL(
        '"setup_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"idempotency_key" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"purge_at" BIGINT NOT NULL, '
        '"record" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_fa0ee6972ed696935b4115c4b8453d29" PRIMARY KEY ("setup_id")'
    ),
)
_SETUP_KEY = ApplicationIndex(
    "__umbod_skill_source_setups_key", "skill_source_setups", ("idempotency_key",), True
)


V5_PERSONAL_TOOL_CATALOGUE = (
    "downstream_mcp_personal_tool_catalogue",
    sql.SQL(
        '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"namespace" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"configuration_revision" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"endpoint_digest" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"fingerprint" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_b69ec73006f3adf5d8e70787e4d037a3" '
        'PRIMARY KEY ("connector_id", "namespace", "configuration_revision", "endpoint_digest", "fingerprint")'
    ),
)


V5_DATA_MIGRATIONS = (
    "data_migrations",
    sql.SQL(
        '"migration_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"completed_at" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_c2f4adf8b001dc0b0a7212fab64ca4a2" PRIMARY KEY ("migration_id")'
    ),
)


V6_CONNECTOR_DELETION_REVIEWS = (
    "connector_deletion_reviews",
    sql.SQL(
        '"interaction_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"payload" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"expires_at" BIGINT NOT NULL, '
        '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_633ff9b01c0b6ce9cf8a3814bd835bce" PRIMARY KEY ("interaction_id")'
    ),
)
_REVIEW_CONNECTOR = ApplicationIndex(
    "__umbod_deletion_reviews_connector", "connector_deletion_reviews", ("connector_id",), False
)


async def _create_connector_deletion_reviews(
    connection: AsyncConnection[DictRow], schema: str
) -> None:
    await connection.execute(create_table(schema, *V6_CONNECTOR_DELETION_REVIEWS))
    await ensure_index(connection, schema, _REVIEW_CONNECTOR, method="btree", create=True)


_REVIEW_TARGET = ApplicationIndex(
    "__umbod_action_reviews_target", "administrator_action_reviews", ("target_key",), False
)


V8_INSTALLED_CONNECTORS = (
    ("portable_installed_fence", sql.SQL(
        '"singleton" TEXT COLLATE pg_catalog."C" NOT NULL, "generation" BIGINT NOT NULL, '
        '"selection_sha256" TEXT COLLATE pg_catalog."C" NOT NULL, "snapshot_sha256" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_e585626b214a64d212750e1b3cb7b952" PRIMARY KEY ("singleton")'
    )),
    ("portable_installed_connectors", sql.SQL(
        '"name" TEXT COLLATE pg_catalog."C" NOT NULL, "directory" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"draft_id" TEXT COLLATE pg_catalog."C" NOT NULL, "connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"generation" BIGINT NOT NULL, "selected" BOOLEAN NOT NULL, "status" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"candidate_id" TEXT COLLATE pg_catalog."C" NOT NULL, "candidate_sha256" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_9f9713cac765ae0447352a8a4549fc5d" PRIMARY KEY ("name", "directory")'
    )),
)


_WEBHOOK_EXPIRY = ApplicationIndex(
    "__umbod_webhook_expiry", "messaging_webhooks", ("expires_us",), False
)


V11_WEBHOOKS = (
    "messaging_webhooks",
    sql.SQL(
        '"address" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"expires_us" BIGINT NOT NULL, "ciphertext" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_beaf8ac400d20c3ff82a71a7057214a5" PRIMARY KEY ("address")'
    ),
)


V12_BOUNDARIES = (
    "filesystem_directory_boundaries",
    sql.SQL(
        '"node_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"inheritance" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_6e3f785a2b5d70a8ad53608cd4c3474d" PRIMARY KEY ("node_id")'
    ),
)


V13_AGENT_GRANTS = (
    "agent_connector_grants",
    sql.SQL(
        '"agent_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
        '"revision" BIGINT NOT NULL, "direct" TEXT COLLATE pg_catalog."C" NOT NULL, '
        'CONSTRAINT "__umbod_pk_841f23f21e96af0ba0c69e0f626220cd" PRIMARY KEY ("agent_id")'
    ),
)


async def _migrate_agents(connection: AsyncConnection[DictRow], schema: str) -> None:
    credentials = sql.Identifier(schema, "agent_credentials")
    reservations = sql.Identifier(schema, "mcp_permission_group_instance_reservations")
    await connection.execute(create_table(schema, *V13_AGENT_GRANTS))
    cursor = await connection.execute(sql.SQL(
        "SELECT agent_id, metadata, group_instance_id, digest, removed FROM {} FOR UPDATE"
    ).format(credentials))
    for row in await cursor.fetchall():
        metadata = upgraded_agent_metadata(**row)
        updated = await connection.execute(
            sql.SQL("UPDATE {} SET metadata = %s WHERE agent_id = %s").format(credentials),
            (metadata, row["agent_id"]),
        )
        if updated.rowcount != 1:
            raise PersistenceStartupError("Incomplete agent identity migration")
    await connection.execute(sql.SQL(
        "INSERT INTO {} (instance_id) SELECT group_instance_id FROM {} ON CONFLICT DO NOTHING"
    ).format(reservations, credentials))
    await connection.execute(sql.SQL("ALTER TABLE {} DROP COLUMN group_instance_id").format(credentials))


async def _create_boundaries(connection: AsyncConnection[DictRow], schema: str) -> None:
    await connection.execute(create_table(schema, *V12_BOUNDARIES))


async def _create_webhooks(connection: AsyncConnection[DictRow], schema: str) -> None:
    await connection.execute(create_table(schema, *V11_WEBHOOKS))
    await ensure_index(connection, schema, _WEBHOOK_EXPIRY, method="btree", create=True)


async def _add_grant_ids(connection: AsyncConnection[DictRow], schema: str) -> None:
    table = sql.Identifier(schema, "mcp_group_capability_permissions")
    await connection.execute(sql.SQL(
        'ALTER TABLE {} ADD COLUMN "grant_id" TEXT COLLATE pg_catalog."C" NOT NULL '
        "DEFAULT pg_catalog.replace(pg_catalog.gen_random_uuid()::text, '-', '')"
    ).format(table))
    await connection.execute(sql.SQL('ALTER TABLE {} ALTER COLUMN "grant_id" DROP DEFAULT').format(table))


async def _create_installed_connectors(connection: AsyncConnection[DictRow], schema: str) -> None:
    for name, definition in V8_INSTALLED_CONNECTORS:
        await connection.execute(create_table(schema, name, definition))


async def _migrate_action_reviews(connection: AsyncConnection[DictRow], schema: str) -> None:
    table = sql.Identifier(schema, _REVIEW_TARGET.table)
    await connection.execute(
        sql.SQL("ALTER TABLE {} RENAME TO {}").format(
            sql.Identifier(schema, _REVIEW_CONNECTOR.table), sql.Identifier(_REVIEW_TARGET.table)
        )
    )
    await connection.execute(sql.SQL("ALTER TABLE {} RENAME COLUMN connector_id TO target_key").format(table))
    await connection.execute(
        sql.SQL(
            "ALTER TABLE {} RENAME CONSTRAINT __umbod_pk_633ff9b01c0b6ce9cf8a3814bd835bce "
            "TO __umbod_pk_ac2f1d506c6e91ccc2f639f405c88960"
        ).format(table)
    )
    await connection.execute(
        sql.SQL("ALTER INDEX {} RENAME TO {}").format(
            sql.Identifier(schema, _REVIEW_CONNECTOR.name), sql.Identifier(_REVIEW_TARGET.name)
        )
    )


async def _create_personal_tool_catalogue(connection: AsyncConnection[DictRow], schema: str) -> None:
    await connection.execute(create_table(schema, *V5_PERSONAL_TOOL_CATALOGUE))
    await connection.execute(create_table(schema, *V5_DATA_MIGRATIONS))


async def _create_skill_source_setups(connection: AsyncConnection[DictRow], schema: str) -> None:
    await connection.execute(create_table(schema, *V4_SKILL_SOURCE_SETUPS))
    await ensure_index(connection, schema, _SETUP_KEY, method="btree", create=True)


async def _create_subscription_grants(
    connection: AsyncConnection[DictRow], schema: str
) -> None:
    await connection.execute(create_table(schema, *V3_SUBSCRIPTION_GRANTS))


def postgresql_migrations(connection: AsyncConnection[DictRow], schema: str) -> tuple[Migration, ...]:
    baseline, filesystem_lookup, subscriptions, setups, catalogue, reviews, actions, installed, grant_ids, sdk, webhooks, boundaries, agents, targets, skills, scopes = POSTGRESQL_REVISIONS
    return (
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
        Migration(
            subscriptions, partial(_create_subscription_grants, connection, schema)
        ),
        Migration(setups, partial(_create_skill_source_setups, connection, schema)),
        Migration(catalogue, partial(_create_personal_tool_catalogue, connection, schema)),
        Migration(reviews, partial(_create_connector_deletion_reviews, connection, schema)),
        Migration(actions, partial(_migrate_action_reviews, connection, schema)),
        Migration(installed, partial(_create_installed_connectors, connection, schema)),
        Migration(grant_ids, partial(_add_grant_ids, connection, schema)),
        Migration(sdk, partial(migrate_sdk_connectors, connection, schema)),
        Migration(webhooks, partial(_create_webhooks, connection, schema)),
        Migration(boundaries, partial(_create_boundaries, connection, schema)),
        Migration(agents, partial(_migrate_agents, connection, schema)),
        Migration(targets, partial(migrate_grant_targets, connection, schema)),
        Migration(skills, partial(migrate_skill_grants, connection, schema)),
        Migration(scopes, partial(migrate_grant_scopes, connection, schema)),
    )


async def migrate_postgresql_schema(
    database: PostgreSQLDatabase, schema: str
) -> tuple[Revision, ...]:
    async with database.schema_connection() as connection:
        baseline, filesystem_lookup, _, setups, *_ = POSTGRESQL_REVISIONS
        migrations = postgresql_migrations(connection, schema)
        applied = await apply_migrations(
            PostgreSQLMigrationHistory(connection, schema), migrations
        )
        await check_grant_key(
            connection, schema, V3_SUBSCRIPTION_GRANTS[0],
            ["publisher_issuer", "publisher_subject", "recipient_issuer", "recipient_subject"],
        )
        await check_grant_key(
            connection, schema, _REVIEW_TARGET.table, ["interaction_id"]
        )
        await check_grant_key(connection, schema, "sdk_installed_fence", ["singleton"])
        await check_grant_key(connection, schema, "sdk_installed_connectors", ["name", "directory"])
        await ensure_index(connection, schema, _REVIEW_TARGET, method="btree", create=False)
        await check_grant_key(connection, schema, V12_BOUNDARIES[0], ["node_id"])
        await check_grant_key(connection, schema, "agent_credentials", ["agent_id"])
        await validate_grant_tables(connection, schema, revision=16)
        await check_grant_key(connection, schema, _WEBHOOK_EXPIRY.table, ["address"])
        await ensure_index(connection, schema, _WEBHOOK_EXPIRY, method="btree", create=False)
        if setups not in applied:
            await ensure_index(connection, schema, _SETUP_KEY, method="btree", create=False)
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
