import pytest

from tests.umbod.infrastructure.telemetry.metric_contract import (
    ACTIVITY_SQL, POINTS_SQL, assert_metric_report, assert_metric_retry, persist_reordered_retry,
)
from umbod.infrastructure.telemetry.postgresql.database import PostgreSQLAnalyticsRuntime
from umbod.infrastructure.telemetry.postgresql.projection_store import PostgreSQLProjectionStore


@pytest.mark.asyncio
async def test_reordered_metric_retry_is_persisted_without_double_counting(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    receipts = await persist_reordered_retry(pg_runtime.create_writer(), PostgreSQLProjectionStore(pg_runtime))
    await assert_metric_report(pg_runtime.create_reader())
    async with pg_runtime.connection() as connection:
        cursor = await connection.execute(POINTS_SQL)
        assert_metric_retry(await cursor.fetchall(), receipts)
        cursor = await connection.execute(ACTIVITY_SQL)
        assert not await cursor.fetchall()
