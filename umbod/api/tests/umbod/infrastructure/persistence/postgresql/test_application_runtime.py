import asyncio
import logging
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, OperationalError, sql
from psycopg.errors import CheckViolation, UniqueViolation
from psycopg_pool import AsyncConnectionPool, PoolClosed
from pydantic import SecretStr

from messaging.models import MessagingEvent
from tests.support.explicit_group_grants import (
    ArtifactGrant,
    ArtifactResource,
    add_while_deleting_group,
    artifact_store,
    register_group_instance,
)
from tests.support.groups import delete_group
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.umbod.infrastructure.persistence.postgresql.support import (
    PostgreSQLNamespace,
)
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.config import PostgreSQLConnectorStoreConfig
from umbod.core.filesystem.models import DirectoryInheritance
from umbod.core.group_grants.models import GroupGrantTarget
from umbod.core.groups import GroupDeleted, GroupInUse
from umbod.core.messaging import DatabaseEventCheckpointStore, DatabaseEventStream
from umbod.core.messaging.stores.subscription_grants import (
    DirectSubscriptionGrant,
    add_direct_grant,
    has_direct_grant,
)
from umbod.core.persistence import PersistenceRuntime, TransactionMode
from umbod.core.skills import SkillRef
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider, create_access_control_driver
from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase


def _configured_runtime(dsn: str, schema: str) -> PersistenceRuntime:
    return ConfiguredPersistenceRuntimeProvider(
        PostgreSQLConnectorStoreConfig(dsn=SecretStr(dsn), schema=schema)
    ).create()


@pytest.mark.asyncio
async def test_directory_boundary_survives_postgresql_restart(namespace: PostgreSQLNamespace) -> None:
    node_id = uuid4()
    initial = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        await initial.readiness.ensure_ready()
        access = create_access_control_driver(database=initial.database)
        assert await access.get_inheritance(node_id) == DirectoryInheritance.INHERIT
        await access.set_inheritance(node_id, DirectoryInheritance.INDEPENDENT)
    finally:
        await initial.shutdown()

    reopened = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        await reopened.readiness.ensure_ready()
        access = create_access_control_driver(database=reopened.database)
        assert await access.get_inheritance(node_id) == DirectoryInheritance.INDEPENDENT
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_independent_configured_runtimes_share_events_and_reopen_cleanly(
    namespace: PostgreSQLNamespace,
) -> None:
    first = _configured_runtime(namespace.dsn, namespace.schema)
    second = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        async with asyncio.timeout(15):
            await asyncio.gather(
                first.readiness.ensure_ready(), second.readiness.ensure_ready()
            )
        ledger = sql.Identifier(namespace.schema, "__umbod_migrations")
        history = await namespace.control.execute(sql.SQL("SELECT version, name FROM {} ORDER BY version").format(ledger))
        assert await history.fetchall() == [(1, "postgresql_application_baseline"), (2, "postgresql_filesystem_parent_hash"), (3, "postgresql_subscription_grants"), (4, "postgresql_skill_source_setups"), (5, "postgresql_personal_tool_catalogue"), (6, "postgresql_connector_deletion_reviews"), (7, "postgresql_administrator_action_reviews"), (8, "postgresql_installed_connectors"), (9, "postgresql_capability_grant_ids"), (10, "postgresql_sdk_connectors"), (11, "postgresql_messaging_webhooks"), (12, "postgresql_filesystem_directory_boundaries"), (13, "postgresql_agent_identities"), (14, "postgresql_grant_targets"), (15, "postgresql_skill_grants"), (16, "postgresql_grant_scopes")]
        appended = await DatabaseEventStream(first.database).append(
            MessagingEvent(
                event_type="connector.publication.changed", subject="connector:shared"
            )
        )
        await first.shutdown()
        await first.shutdown()
        assert await DatabaseEventStream(second.database).list_after(0, 10) == [
            appended
        ]
        await DatabaseEventCheckpointStore(
            second.database
        ).save_last_processed_sequence("consumer", appended.sequence)
    finally:
        await asyncio.gather(first.shutdown(), second.shutdown())

    reopened = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        await reopened.readiness.ensure_ready()
        assert (
            await DatabaseEventCheckpointStore(
                reopened.database
            ).get_last_processed_sequence("consumer")
            == appended.sequence
        )
        later = await DatabaseEventStream(reopened.database).append(appended.event)
        assert later.sequence > appended.sequence
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_future_revision_blocks_postgresql_readiness_without_creating_application_tables(
    namespace: PostgreSQLNamespace,
) -> None:
    ledger = sql.Identifier(namespace.schema, "__umbod_migrations")
    await namespace.control.execute(sql.SQL("CREATE TABLE {} (version INTEGER PRIMARY KEY, name TEXT)").format(ledger))
    await namespace.control.execute(sql.SQL("INSERT INTO {} VALUES (1, 'postgresql_application_baseline'), (2, 'postgresql_filesystem_parent_hash'), (3, 'postgresql_subscription_grants'), (4, 'postgresql_skill_source_setups'), (5, 'postgresql_personal_tool_catalogue'), (6, 'postgresql_connector_deletion_reviews'), (7, 'postgresql_administrator_action_reviews'), (8, 'postgresql_installed_connectors'), (9, 'postgresql_capability_grant_ids'), (10, 'postgresql_sdk_connectors'), (11, 'postgresql_messaging_webhooks'), (12, 'postgresql_filesystem_directory_boundaries'), (13, 'postgresql_agent_identities'), (14, 'postgresql_grant_targets'), (15, 'postgresql_skill_grants'), (16, 'postgresql_grant_scopes'), (17, 'future')").format(ledger))
    runtime = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        with pytest.raises(RuntimeError, match="migration history is newer"):
            await runtime.readiness.ensure_ready()
        tables = await namespace.control.execute(
            "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = %s", (namespace.schema,)
        )
        assert await tables.fetchall() == [("__umbod_migrations",)]
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_configured_runtime_prepares_check_constraints_and_indexes(
    namespace: PostgreSQLNamespace,
) -> None:
    runtime = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        await runtime.readiness.ensure_ready()
        cursor = await namespace.control.execute(
            "SELECT indexname FROM pg_catalog.pg_indexes WHERE schemaname = %s",
            (namespace.schema,),
        )
        indexes = {name for (name,) in await cursor.fetchall()}
        assert {
            "__umbod_filesystem_namespace_root",
            "__umbod_usage_day",
            "__umbod_usage_owner_day",
            "__umbod_usage_daily_day",
            "__umbod_usage_tool_daily_day",
            "__umbod_downstream_public_path",
            "__umbod_event_type_sequence",
            "__umbod_permission_group_instance",
            "__umbod_skill_source_setups_key",
            "__umbod_action_reviews_target",
            "__umbod_webhook_expiry",
            "__umbod_explicit_grant_resource",
        } <= indexes
        with pytest.raises(CheckViolation):
            await namespace.control.execute(
                sql.SQL(
                    "INSERT INTO {} (consumer_id, sequence) VALUES ('invalid', -1)"
                ).format(sql.Identifier(namespace.schema, "messaging_checkpoints"))
            )
        with pytest.raises(CheckViolation):
            await namespace.control.execute(
                sql.SQL(
                    "INSERT INTO {} (connector_id, connector_kind, state, description, revision) "
                    "VALUES ('invalid', 'native', 'system', 'unexpected', 1)"
                ).format(
                    sql.Identifier(
                        namespace.schema, "connector_capability_description_overrides"
                    )
                )
            )
        group_insert = sql.SQL(
            "INSERT INTO {} (group_id, label, description, revision, instance_id) "
            "VALUES (%s, 'label', 'description', 1, 'same-instance')"
        ).format(sql.Identifier(namespace.schema, "mcp_permission_groups"))
        await namespace.control.execute(group_insert, ("first",))
        with pytest.raises(UniqueViolation):
            await namespace.control.execute(group_insert, ("second",))
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_configured_runtime_persists_and_prunes_skill_grants(
    namespace: PostgreSQLNamespace,
) -> None:
    runtime = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        await runtime.readiness.ensure_ready()
        database = runtime.database
        source = await configure_skill_source(database)
        group = await register_skill_group(database, "team")
        snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
        await publish_skills(snapshots, source, "live", "triage", "review")
        ref = SkillRef(source_id=source.id, name="triage")
        grants = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)


        assert await grants.grant(group, ref) is True
        assert await grants.grant(group, ref) is True
        assert await grants.list_for_group(group) == (ref,)
        assert await delete_group(database, group.group_id) == GroupInUse()
        await publish_skills(snapshots, source, "remove", "review")
        assert await grants.list_for_group(group) == ()
        assert await delete_group(database, group.group_id) == GroupDeleted()
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_independent_runtimes_share_explicit_grants_and_group_deletion_guard(
    namespace: PostgreSQLNamespace,
) -> None:
    first = _configured_runtime(namespace.dsn, namespace.schema)
    second = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        await first.readiness.ensure_ready()
        await second.readiness.ensure_ready()
        group = await register_group_instance(first.database, "team")
        resource = ArtifactResource(kind="artifact", collection="policies", name="Release")
        grant = ArtifactGrant(target=GroupGrantTarget(kind="group", instance_id=group.instance_id), resource=resource, action="read")
        assert await add_while_deleting_group(first.database, second.database, group, grant) == GroupInUse()

        async with second.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            store = artifact_store(session)
            assert await store.list_for_target(grant.target) == (grant,)
            assert await store.revoke_resource(resource) == 1
        assert await delete_group(second.database, group.group_id) == GroupDeleted()
    finally:
        await asyncio.gather(first.shutdown(), second.shutdown())


@pytest.mark.asyncio
async def test_direct_subscription_grant_at_portable_key_limit(
    namespace: PostgreSQLNamespace,
) -> None:
    runtime = _configured_runtime(namespace.dsn, namespace.schema)
    grant = DirectSubscriptionGrant(
        publisher_issuer="issuer", publisher_subject="界" * 676,
        recipient_issuer="issuer", recipient_subject="follower",
    )
    try:
        await runtime.readiness.ensure_ready()
        assert grant.fits_key_limit()
        async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await add_direct_grant(session, grant)
        async with runtime.database.read_session() as session:
            assert await has_direct_grant(session, grant)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_readiness_rejects_missing_subscription_primary_key(
    namespace: PostgreSQLNamespace,
) -> None:
    initial = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        await initial.readiness.ensure_ready()
    finally:
        await initial.shutdown()
    await namespace.control.execute(
        sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
            sql.Identifier(namespace.schema, "messaging_subscription_grants"),
            sql.Identifier("__umbod_pk_a4752acae98d9e8c14692a02cf17659c"),
        )
    )
    reopened = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        with pytest.raises(RuntimeError, match="schema is incompatible"):
            await reopened.readiness.ensure_ready()
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_readiness_rejects_grant_table_without_primary_key(
    namespace: PostgreSQLNamespace,
) -> None:
    await namespace.control.execute(
        sql.SQL(
            "CREATE TABLE {} (group_instance_id TEXT, resource_kind TEXT, resource_key TEXT, action TEXT)"
        ).format(sql.Identifier(namespace.schema, "explicit_group_grants"))
    )
    runtime = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        with pytest.raises(RuntimeError, match="schema is incompatible"):
            await runtime.readiness.ensure_ready()
    finally:
        await runtime.shutdown()


    tables = await namespace.control.execute(
        "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = %s", (namespace.schema,)
    )
    assert await tables.fetchall() == [("explicit_group_grants",)]


@pytest.mark.parametrize("object_kind", ["index", "check"])
@pytest.mark.asyncio
async def test_readiness_rejects_mismatched_application_schema_objects(
    namespace: PostgreSQLNamespace, object_kind: str
) -> None:
    initial = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        await initial.readiness.ensure_ready()
    finally:
        await initial.shutdown()
    if object_kind == "index":
        await namespace.control.execute(
            sql.SQL("DROP INDEX {}").format(
                sql.Identifier(namespace.schema, "__umbod_downstream_public_path")
            )
        )
        await namespace.control.execute(
            sql.SQL(
                "CREATE INDEX __umbod_downstream_public_path ON {} (public_path)"
            ).format(
                sql.Identifier(namespace.schema, "downstream_mcp_connector_definitions")
            )
        )
    else:
        await namespace.control.execute(
            sql.SQL(
                "ALTER TABLE {} DROP CONSTRAINT __umbod_checkpoint_sequence, "
                "ADD CONSTRAINT __umbod_checkpoint_sequence CHECK (sequence >= -1)"
            ).format(sql.Identifier(namespace.schema, "messaging_checkpoints"))
        )
    reopened = _configured_runtime(namespace.dsn, namespace.schema)
    try:
        with pytest.raises(RuntimeError, match="schema is incompatible"):
            await reopened.readiness.ensure_ready()
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_missing_schema_fails_readiness_and_closes_pool(
    namespace: PostgreSQLNamespace,
) -> None:
    runtime = _configured_runtime(namespace.dsn, f"absent_{uuid4().hex}")
    try:
        with pytest.raises(RuntimeError, match="schema setup failed"):
            await runtime.readiness.ensure_ready()
        with pytest.raises(PoolClosed):
            async with runtime.database.read_session():
                pytest.fail("Expected a closed persistence pool")
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_cancelled_schema_preparation_closes_the_configured_pool(
    namespace: PostgreSQLNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    preparing = asyncio.Event()
    runtime = _configured_runtime(namespace.dsn, namespace.schema)

    async def hold_preparation(_database: PostgreSQLDatabase, _schema: str) -> None:
        preparing.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(
        "umbod.infrastructure.persistence.postgresql.runtime.prepare_postgresql_application_schema",
        hold_preparation,
    )
    startup = asyncio.create_task(runtime.readiness.ensure_ready())
    try:
        await asyncio.wait_for(preparing.wait(), timeout=10)
        startup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await startup
        with pytest.raises(PoolClosed):
            async with runtime.database.read_session():
                pytest.fail("Expected cancellation to close the persistence pool")
    finally:
        if not startup.done():
            startup.cancel()
            await asyncio.gather(startup, return_exceptions=True)
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_cancelled_shutdown_finishes_closing_the_pool(
    namespace: PostgreSQLNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _configured_runtime(namespace.dsn, namespace.schema)
    await runtime.readiness.ensure_ready()
    started, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    close = AsyncConnectionPool.close

    async def delayed_close(pool: AsyncConnectionPool) -> None:
        started.set()
        await release.wait()
        await close(pool)
        closed.set()

    monkeypatch.setattr(AsyncConnectionPool, "close", delayed_close)
    shutdown = asyncio.create_task(runtime.shutdown())
    try:
        await asyncio.wait_for(started.wait(), timeout=10)
        shutdown.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(shutdown, timeout=10)
        assert closed.is_set()
    finally:
        release.set()
        await asyncio.gather(shutdown, return_exceptions=True)
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_connection_failure_does_not_log_connection_secret(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "postgres-password-redaction-sentinel"
    wait = AsyncConnectionPool.wait

    async def refuse_connection(
        _cls: type[AsyncConnection], _conninfo: str, **_kwargs: object
    ) -> AsyncConnection:
        raise OperationalError(f"Synthetic connection failure with password={secret}")

    async def short_wait(pool: AsyncConnectionPool, timeout: float = 30.0) -> None:
        await wait(pool, timeout=min(timeout, 0.1))

    monkeypatch.setattr(AsyncConnection, "connect", classmethod(refuse_connection))
    monkeypatch.setattr(AsyncConnectionPool, "wait", short_wait)
    caplog.set_level(logging.WARNING, logger="psycopg.pool")
    runtime = _configured_runtime(
        f"host=127.0.0.1 port=1 user=umbod dbname=umbod password={secret}", "public"
    )
    try:
        with pytest.raises(
            RuntimeError, match="connection did not become ready"
        ) as failure:
            await runtime.readiness.ensure_ready()
        assert secret not in str(failure.value)
        with pytest.raises(PoolClosed):
            async with runtime.database.read_session():
                pytest.fail("Expected a closed persistence pool")
    finally:
        await runtime.shutdown()

    assert any(
        record.name == "psycopg.pool"
        and record.levelno == logging.WARNING
        and record.getMessage().startswith("error connecting in ")
        and record.getMessage().endswith(
            "PostgreSQL connection failed; check the server and credentials"
        )
        for record in caplog.records
    )
    assert secret not in caplog.text
