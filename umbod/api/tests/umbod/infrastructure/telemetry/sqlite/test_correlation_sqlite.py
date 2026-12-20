from pathlib import Path

import pytest

from tests.umbod.infrastructure.telemetry.correlation_contract import FACTS, LINKS, ORDERS, assert_correlated, assert_late_alias_usage, assert_owned_projection, publish
from umbod.core.telemetry import TelemetrySignal
from umbod.infrastructure.telemetry.retention_logging import create_archive_retention_signal
from umbod.infrastructure.telemetry.sqlite.database import SqliteAnalyticsRuntime
from umbod.infrastructure.telemetry.sqlite.projection_store import SqliteProjectionStore
from umbod.infrastructure.telemetry.sqlite.retention import utc_now
from umbod.infrastructure.telemetry.sqlite.schema import ensure_schema


@pytest.mark.asyncio
async def test_usage_resolves_late_bridges_without_destroying_sources(tmp_path: Path) -> None:
    runtime = SqliteAnalyticsRuntime(
        tmp_path / "usage.sqlite3", (), retention_events=create_archive_retention_signal(),
    )
    try:
        await runtime.ensure_ready()
        await assert_late_alias_usage(runtime.create_writer(), SqliteProjectionStore(runtime, utc_now), runtime.create_reader())
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_owned_projection_is_stable_across_ingestion(tmp_path: Path) -> None:
    runtime = SqliteAnalyticsRuntime(
        tmp_path / "usage.sqlite3", (), retention_events=create_archive_retention_signal(),
    )
    try:
        await runtime.ensure_ready()
        await assert_owned_projection(runtime.create_writer(), SqliteProjectionStore(runtime, utc_now), runtime.create_reader())
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ORDERS)
async def test_tool_result_and_span_share_one_activity(tmp_path: Path, order: tuple[TelemetrySignal, ...]) -> None:
    runtime = SqliteAnalyticsRuntime(
        tmp_path / "analytics.sqlite3", (), retention_events=create_archive_retention_signal(),
    )
    try:
        await runtime.ensure_ready()
        claims = await publish(runtime.create_writer(), SqliteProjectionStore(runtime, utc_now), order)
        async with runtime.connection() as connection:
            await connection.execute("DROP TABLE analytics_metric_points")
            await connection.execute("PRAGMA user_version = 6")
            await ensure_schema(connection)
            assert not await connection.execute_fetchall("SELECT * FROM analytics_metric_points")
            facts = await connection.execute_fetchall(FACTS)
            links = await connection.execute_fetchall(LINKS)
        assert_correlated(claims, [dict(row) for row in facts], [dict(row) for row in links])
    finally:
        await runtime.shutdown()
