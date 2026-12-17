import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from psycopg import sql

from tests.umbod.infrastructure.persistence.postgresql.support import PostgreSQLNamespace
from umbod.config import AppConfig, PostgreSQLConnectorStoreConfig
from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics import ArchivedSignalBatch, OwnedLog, TelemetryAnalyticsUnavailable
from umbod.core.telemetry.analytics.replay import ReplayBatch
from umbod.core.telemetry.processing import Claim
from umbod.infrastructure import create_configured_analytics_runtime, create_log_archive_backfill, retry_telemetry_projection
from umbod.infrastructure.telemetry.postgresql.database import PostgreSQLAnalyticsRuntime
from umbod.infrastructure.telemetry.retention_worker import ASYNCIO_ARCHIVE_RETENTION_SCHEDULE
from umbod.infrastructure.telemetry.postgresql.projection_store import PostgreSQLProjectionStore

pytestmark = pytest.mark.asyncio


@pytest.fixture
def cluster(pg_store: PostgreSQLConnectorStoreConfig, tmp_path: Path) -> AppConfig:
    return AppConfig(
        runtime={"deployment_mode": "cluster"}, connector_store=pg_store,
        filesystem={"content": {
            "type": "s3", "bucket": "shared-files", "region": "us-east-1",
            "endpoint_url": "", "prefix": "", "addressing_style": "auto",
        }},
        telemetry_analytics={
            "enabled": True, "sqlite_path": str(tmp_path / "unused.sqlite3"),
            "raw_archive_enabled": True, "raw_archive_all_signals": True,
        },
    )


def _batch(received_at: datetime) -> ArchivedSignalBatch:
    return ArchivedSignalBatch(
        owner=OwnedLog(kind="owned", owner_id="alice"), signal=TelemetrySignal.TRACES,
        received_at=received_at, encoding="json",
        raw_payload=b'''{"resourceSpans":[{"scopeSpans":[{"spans":[{
            "traceId":"1234567890abcdef1234567890abcdef", "spanId":"1234567890abcdef",
            "attributes":[{"key":"gen_ai.operation.name","value":{"stringValue":"chat"}}]
        }]}]}]}''',
    )


async def test_cluster_provisions_once_and_reclaims_abandoned_work_without_local_files(
    cluster: AppConfig, pg_store: PostgreSQLConnectorStoreConfig,
) -> None:
    seed = PostgreSQLAnalyticsRuntime(pg_store, 30, mode="server", schedule=ASYNCIO_ARCHIVE_RETENTION_SCHEDULE)
    replica = PostgreSQLAnalyticsRuntime(pg_store, 30, mode="server", schedule=ASYNCIO_ARCHIVE_RETENTION_SCHEDULE)
    try:
        await asyncio.gather(seed.ensure_ready(), replica.ensure_ready())
        await seed.create_writer().append_signal(_batch(datetime.now(UTC)))
        abandoned = await PostgreSQLProjectionStore(seed).claim()
        assert isinstance(abandoned, Claim)
        await seed.shutdown()
        async with replica.connection() as connection:
            await connection.execute("UPDATE analytics_projection_leases SET available_at_us = 0")
        workers = [create_configured_analytics_runtime(cluster) for _ in range(2)]
        try:
            await asyncio.gather(*(worker.ensure_ready() for worker in workers))
            async with asyncio.timeout(10):
                while True:
                    async with replica.connection() as connection:
                        cursor = await connection.execute("SELECT projection_state FROM analytics_raw_batches")
                        if await cursor.fetchall() == [{"projection_state": "completed"}]:
                            break
                    await asyncio.sleep(0.05)
            assert not await PostgreSQLProjectionStore(replica).complete(abandoned, ())
            assert not await retry_telemetry_projection(cluster, abandoned.receipt.id)
            async with replica.connection() as connection:
                cursor = await connection.execute(
                    "SELECT owner_id FROM analytics_projection_evidence JOIN analytics_activity_facts USING(activity_id)"
                )
                assert await cursor.fetchall() == [{"owner_id": "alice"}]
        finally:
            await asyncio.gather(*(worker.shutdown() for worker in workers))
        assert not await asyncio.to_thread(Path(cluster.telemetry_analytics.sqlite_path).exists)
    finally:
        await asyncio.gather(seed.shutdown(), replica.shutdown())


async def test_cluster_maintenance_never_initializes_or_mutates_an_unknown_schema(
    cluster: AppConfig, pg_namespace: PostgreSQLNamespace,
) -> None:
    for apply in (False, True):
        with pytest.raises(TelemetryAnalyticsUnavailable):
            async with create_log_archive_backfill(cluster, apply=apply) as store:
                await store.preview(ReplayBatch(batch_id=1))
    with pytest.raises(TelemetryAnalyticsUnavailable):
        await retry_telemetry_projection(cluster, 1)
    cursor = await pg_namespace.control.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (pg_namespace.schema,),
    )
    assert await cursor.fetchall() == []


async def test_newer_analytics_schema_stops_startup_without_fallback(
    cluster: AppConfig, pg_namespace: PostgreSQLNamespace,
) -> None:
    await pg_namespace.control.execute(sql.SQL(
        "CREATE TABLE {}.analytics_schema(version int); INSERT INTO {}.analytics_schema VALUES (99)"
    ).format(sql.Identifier(pg_namespace.schema), sql.Identifier(pg_namespace.schema)))
    runtime = create_configured_analytics_runtime(cluster)
    try:
        with pytest.raises(TelemetryAnalyticsUnavailable, match="Incompatible analytics schema"):
            await runtime.ensure_ready()
    finally:
        await runtime.shutdown()
    assert not await asyncio.to_thread(Path(cluster.telemetry_analytics.sqlite_path).exists)


async def test_retention_removes_only_expired_receipts_across_replicas(
    pg_runtime: PostgreSQLAnalyticsRuntime, pg_store: PostgreSQLConnectorStoreConfig,
) -> None:
    now = datetime.now(UTC)
    await pg_runtime.create_writer().append_signal(_batch(now - timedelta(days=31)))
    await pg_runtime.create_writer().append_signal(_batch(now))
    second = PostgreSQLAnalyticsRuntime(pg_store, 30, mode="server", schedule=ASYNCIO_ARCHIVE_RETENTION_SCHEDULE)
    try:
        await second.ensure_ready()
        async with pg_runtime.connection() as connection:
            cursor = await connection.execute("SELECT id FROM analytics_raw_batches")
            assert await cursor.fetchall() == [{"id": 2}]
    finally:
        await second.shutdown()
