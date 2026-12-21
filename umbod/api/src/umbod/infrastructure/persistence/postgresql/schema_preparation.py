from functools import partial

from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow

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
    check_grant_key,
    ensure_baseline,
    ensure_index,
)
from umbod.infrastructure.persistence.postgresql.baseline_ddl import create_table
from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase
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


async def migrate_postgresql_schema(
    database: PostgreSQLDatabase, schema: str
) -> tuple[Revision, ...]:
    async with database.schema_connection() as connection:
        baseline, filesystem_lookup, subscriptions, setups, catalogue, reviews, actions = POSTGRESQL_REVISIONS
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
            Migration(
                subscriptions, partial(_create_subscription_grants, connection, schema)
            ),
            Migration(setups, partial(_create_skill_source_setups, connection, schema)),
            Migration(catalogue, partial(_create_personal_tool_catalogue, connection, schema)),
            Migration(reviews, partial(_create_connector_deletion_reviews, connection, schema)),
            Migration(actions, partial(_migrate_action_reviews, connection, schema)),
        )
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
        await ensure_index(connection, schema, _REVIEW_TARGET, method="btree", create=False)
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
