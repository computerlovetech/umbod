import asyncio
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
import pytest

from umbod.config import AppConfig
from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics import ArchivedSignalBatch, OwnedLog
from umbod.infrastructure import create_configured_analytics_runtime, retry_telemetry_projection

pytestmark = pytest.mark.asyncio

_TRACE = b'''{"resourceSpans":[{"scopeSpans":[{"spans":[{
    "traceId":"1234567890abcdef1234567890abcdef", "spanId":"1234567890abcdef",
    "attributes":[{"key":"gen_ai.operation.name","value":{"stringValue":"chat"}}]
}]}]}]}'''


def _config(path: Path, *, processing: bool) -> AppConfig:
    return AppConfig(telemetry_analytics={
        "enabled": True, "sqlite_path": str(path), "raw_archive_enabled": True,
        "raw_archive_all_signals": processing,
    })


async def test_two_runtimes_drain_retained_work_without_duplicate_span_facts(tmp_path: Path) -> None:
    path = tmp_path / "analytics.db"
    config = _config(path, processing=True)
    seed = create_configured_analytics_runtime(_config(path, processing=False))
    try:
        await seed.ensure_ready()
        for owner in ("alice", "bob", "alice", "bob"):
            await seed.create_writer().append_signal(ArchivedSignalBatch(
                raw_payload=_TRACE, signal=TelemetrySignal.TRACES, encoding="json",
                owner=OwnedLog(kind="owned", owner_id=owner), received_at=datetime.now(UTC),
            ))
    finally:
        await seed.shutdown()

    async with aiosqlite.connect(path) as connection:
        assert await connection.execute_fetchall(
            "SELECT DISTINCT projection_state FROM analytics_raw_batches"
        ) == [("pending",)]
        await connection.execute("UPDATE analytics_raw_batches SET projection_state = 'failed' WHERE id = 1")
        await connection.commit()
        assert await retry_telemetry_projection(config, 1)
        assert not await retry_telemetry_projection(config, 1)

        workers = [create_configured_analytics_runtime(config) for _ in range(2)]
        try:
            await asyncio.gather(*(worker.ensure_ready() for worker in workers))
            async with asyncio.timeout(10):
                while await connection.execute_fetchall(
                    "SELECT id FROM analytics_raw_batches WHERE projection_state != 'completed'"
                ):
                    await asyncio.sleep(0.05)
        finally:
            await asyncio.gather(*(worker.shutdown() for worker in workers))

        assert await connection.execute_fetchall(
            "SELECT owner_id, count(*), count(DISTINCT activity_id) FROM analytics_projection_evidence "
            "GROUP BY owner_id ORDER BY owner_id"
        ) == [("alice", 2, 1), ("bob", 2, 1)]
        assert await connection.execute_fetchall("SELECT count(*) FROM analytics_activity_facts") == [(2,)]
        assert await connection.execute_fetchall("SELECT count(*) FROM analytics_projection_leases") == [(0,)]
        assert not await retry_telemetry_projection(config, 1)
