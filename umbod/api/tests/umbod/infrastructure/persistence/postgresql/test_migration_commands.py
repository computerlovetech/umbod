import asyncio

import pytest
from psycopg import sql
from pydantic import SecretStr

from tests.umbod.infrastructure.persistence.postgresql.support import (
    PostgreSQLNamespace,
)
from umbod.config import PostgreSQLConnectorStoreConfig
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure import create_database_migrations


@pytest.mark.asyncio
async def test_status_is_read_only_and_competing_commands_apply_once(
    namespace: PostgreSQLNamespace,
) -> None:
    config = PostgreSQLConnectorStoreConfig(
        dsn=SecretStr(namespace.dsn), schema=namespace.schema
    )
    commands = create_database_migrations(config)
    initial = await commands.status()
    assert initial.applied == ()
    assert [revision.name for revision in initial.pending] == [
        "postgresql_application_baseline",
        "postgresql_filesystem_parent_hash",
        "postgresql_subscription_grants",
        "postgresql_skill_source_setups",
        "postgresql_personal_tool_catalogue",
        "postgresql_connector_deletion_reviews",
        "postgresql_administrator_action_reviews",
        "postgresql_installed_connectors",
        "postgresql_capability_grant_ids",
        "postgresql_sdk_connectors",
        "postgresql_messaging_webhooks",
        "postgresql_filesystem_directory_boundaries",
        "postgresql_agent_identities",
        "postgresql_grant_targets",
        "postgresql_skill_grants",
        "postgresql_grant_scopes",
    ]
    cursor = await namespace.control.execute(
        "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = %s",
        (namespace.schema,),
    )
    assert await cursor.fetchall() == []

    first, second = await asyncio.gather(commands.apply(), commands.apply())
    assert first + second == initial.pending
    status = await commands.status()
    assert status.applied == initial.pending
    assert status.pending == ()


@pytest.mark.asyncio
async def test_status_refuses_missing_schema_or_divergent_history(
    namespace: PostgreSQLNamespace,
) -> None:
    dsn = SecretStr(namespace.dsn)
    missing = PostgreSQLConnectorStoreConfig(
        dsn=dsn, schema=namespace.schema + "_missing"
    )
    with pytest.raises(PersistenceStartupError):
        await create_database_migrations(missing).status()

    commands = create_database_migrations(
        PostgreSQLConnectorStoreConfig(dsn=dsn, schema=namespace.schema)
    )
    await commands.apply()
    await namespace.control.execute(
        sql.SQL("UPDATE {} SET name = 'unexpected' WHERE version = 1").format(
            sql.Identifier(namespace.schema, "__umbod_migrations")
        )
    )
    with pytest.raises(PersistenceStartupError, match="does not match"):
        await commands.status()
