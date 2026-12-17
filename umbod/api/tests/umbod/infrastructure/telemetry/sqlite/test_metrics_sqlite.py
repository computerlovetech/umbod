from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.umbod.infrastructure.telemetry.metric_contract import (
    ACTIVITY_SQL, POINTS_SQL, assert_metric_report, assert_metric_retry, persist_reordered_retry,
)
from umbod.infrastructure.telemetry.retention_logging import create_archive_retention_signal
from umbod.infrastructure.telemetry.sqlite.database import SqliteAnalyticsRuntime
from umbod.infrastructure.telemetry.sqlite.projection_store import SqliteProjectionStore


@pytest.mark.asyncio
async def test_reordered_metric_retry_is_persisted_without_double_counting(tmp_path: Path) -> None:
    runtime = SqliteAnalyticsRuntime(
        tmp_path / "metrics.sqlite3", (), retention_events=create_archive_retention_signal(),
    )
    try:
        await runtime.ensure_ready()
        store = SqliteProjectionStore(runtime, lambda: datetime.now(UTC))
        receipts = await persist_reordered_retry(runtime.create_writer(), store)
        await assert_metric_report(runtime.create_reader())
        async with runtime.connection() as connection:
            rows = await connection.execute_fetchall(POINTS_SQL)
            assert_metric_retry([dict(row) for row in rows], receipts)
            assert not await connection.execute_fetchall(ACTIVITY_SQL)
    finally:
        await runtime.shutdown()
