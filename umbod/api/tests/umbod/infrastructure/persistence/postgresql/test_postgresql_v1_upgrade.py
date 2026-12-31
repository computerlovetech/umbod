import asyncio
from hashlib import shake_256
from pathlib import Path

import pytest
from psycopg import sql
from pydantic import SecretStr

from tests.umbod.infrastructure.persistence.postgresql.support import (
    PostgreSQLNamespace,
)
from umbod.config import PostgreSQLConnectorStoreConfig
from umbod.infrastructure import create_database_migrations
from umbod.infrastructure.persistence.migrations.operations import DatabaseMigrations


@pytest.fixture
def snapshot() -> str:
    return (Path(__file__).parents[1] / "fixtures/v1/postgresql.sql").read_text()


async def restore_v1(
    namespace: PostgreSQLNamespace, snapshot: str
) -> DatabaseMigrations:
    async with namespace.control.transaction():
        await namespace.control.execute(
            sql.SQL("SET LOCAL search_path TO {}").format(
                sql.Identifier(namespace.schema)
            )
        )
        await namespace.control.execute(snapshot)
    return create_database_migrations(
        PostgreSQLConnectorStoreConfig(
            dsn=SecretStr(namespace.dsn), schema=namespace.schema
        )
    )


@pytest.mark.asyncio
async def test_postgresql_v1_upgrade_preserves_data_and_history(
    namespace: PostgreSQLNamespace, snapshot: str
) -> None:
    commands = await restore_v1(namespace, snapshot)
    before = await commands.status()
    assert [revision.version for revision in before.applied] == [1]
    assert [revision.name for revision in before.pending] == [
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
    schema = sql.Identifier(namespace.schema)
    history = sql.SQL("SELECT * FROM {}.__umbod_migrations WHERE version=1").format(
        schema
    )
    original = await (await namespace.control.execute(history)).fetchone()
    long_name = shake_256(b"filesystem").hexdigest(4096)
    await namespace.control.execute(
        sql.SQL(
            "INSERT INTO {}.filesystem_nodes VALUES ('c', 'root', %s, 1, 'payload')"
        ).format(schema),
        (long_name,),
    )
    await namespace.control.execute(sql.SQL(
        "INSERT INTO {}.mcp_group_capability_permissions VALUES "
        "('engineering', 'alpha', 'tool', 'echo'), ('engineering', 'alpha', 'prompt', 'echo')"
    ).format(schema))
    first, second = await asyncio.gather(commands.apply(), commands.apply())
    assert first + second == before.pending
    assert await commands.apply() == ()
    assert (await commands.status()).applied == before.applied + before.pending
    assert await (await namespace.control.execute(history)).fetchone() == original
    cursor = await namespace.control.execute(sql.SQL(
        "SELECT capability_kind, grant_id FROM {}.mcp_capability_grants "
        "WHERE target_kind = 'group' AND target_id = 'engineering' AND connector_id = 'alpha' AND capability_key = 'echo'"
    ).format(schema))
    grants = await cursor.fetchall()
    assert {kind for kind, _ in grants} == {"prompt", "tool"}
    assert len({marker for _, marker in grants if len(marker) == 32}) == 2
    nodes = await namespace.control.execute(
        sql.SQL("SELECT * FROM {}.filesystem_nodes ORDER BY node_id").format(schema)
    )
    assert await nodes.fetchall() == [
        ("a", "root", "Résumé", 7, '{"value":"one"}'),
        ("b", "other", "Résumé", 2, '{"value":"two"}'),
        ("c", "root", long_name, 1, "payload"),
    ]
    checkpoints = await namespace.control.execute(
        sql.SQL("SELECT * FROM {}.messaging_checkpoints").format(schema)
    )
    assert await checkpoints.fetchall() == [("worker", 42)]
    index = await namespace.control.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname=%s AND indexname='__umbod_filesystem_parent_hash'",
        (namespace.schema,),
    )
    assert await index.fetchall() == [
        (
            f"CREATE INDEX __umbod_filesystem_parent_hash ON {namespace.schema}.filesystem_nodes USING hash (parent_id)",
        )
    ]


@pytest.mark.asyncio
async def test_postgresql_v1_failed_validation_rolls_back_index_and_history(
    namespace: PostgreSQLNamespace, snapshot: str
) -> None:
    commands = await restore_v1(namespace, snapshot)
    before = await commands.status()
    schema = sql.Identifier(namespace.schema)
    await namespace.control.execute(
        sql.SQL("DROP INDEX {}.__umbod_usage_day").format(schema)
    )
    with pytest.raises(ValueError, match="index"):
        await commands.apply()
    assert await commands.status() == before
    index = await namespace.control.execute(
        "SELECT indexname FROM pg_indexes WHERE schemaname=%s AND indexname='__umbod_filesystem_parent_hash'",
        (namespace.schema,),
    )
    assert await index.fetchall() == []
    await namespace.control.execute(
        sql.SQL(
            "CREATE INDEX __umbod_usage_day ON {}.personal_usage_events(day)"
        ).format(schema)
    )
    assert await commands.apply() == before.pending
