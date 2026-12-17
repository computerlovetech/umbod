from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.umbod.infrastructure.telemetry.collection_contract import INSERT, assert_retained_collection, receipt_rows
from umbod.infrastructure.telemetry.retention_logging import create_archive_retention_signal
from umbod.infrastructure.telemetry.sqlite.database import SqliteAnalyticsRuntime


@pytest.mark.asyncio
async def test_sqlite_collection_only_counts_retained_owned_receipts(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    runtime = SqliteAnalyticsRuntime.with_retention(
        tmp_path / "collection.sqlite3", (), raw_archive_retention_days=30, clock=lambda: now,
        retention_events=create_archive_retention_signal(),
    )
    try:
        await runtime.ensure_ready()
        async with runtime.connection() as connection:
            await connection.executemany(INSERT, receipt_rows(now))
            await connection.commit()
        await assert_retained_collection(runtime.create_collection_reader(), now)
    finally:
        await runtime.shutdown()
