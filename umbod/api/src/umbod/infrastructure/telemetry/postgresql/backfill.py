from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg

from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable
from umbod.core.telemetry.analytics.backfill import (
    BackfillSelectionLimitExceeded,
    BackfillSelectionResult,
    BackfillWindow,
)
from umbod.core.telemetry.analytics.replay import LogArchiveReplay, ReplayBatch, ReplaySummary

from ..values import to_microseconds
from .database import PostgreSQLAnalyticsRuntime
from .replay import RETAINED_LOG


@asynccontextmanager
async def _archive_operation() -> AsyncIterator[None]:
    try:
        yield
        return
    except (psycopg.Error, OSError, ValueError, OverflowError):
        pass
    raise TelemetryAnalyticsUnavailable("Telemetry archive backfill is unavailable")


class PostgreSQLLogArchiveBackfill:
    def __init__(self, runtime: PostgreSQLAnalyticsRuntime, replay: LogArchiveReplay) -> None:
        self._runtime = runtime
        self._replay = replay

    async def select(self, window: BackfillWindow) -> BackfillSelectionResult:
        async with _archive_operation(), self._runtime.connection() as connection:
            cursor = await connection.execute(
                "SELECT id FROM analytics_raw_batches WHERE received_at_us >= %s AND received_at_us < %s AND "
                + RETAINED_LOG + " ORDER BY received_at_us, id LIMIT %s",
                (to_microseconds(window.start), to_microseconds(window.end), self._runtime.retention_days, window.limit + 1),
            )
            rows = await cursor.fetchall()
            if len(rows) > window.limit:
                return BackfillSelectionLimitExceeded()
            return tuple(ReplayBatch(batch_id=row["id"]) for row in rows)

    async def preview(self, batch: ReplayBatch) -> ReplaySummary:
        async with _archive_operation():
            return await self._replay.preview(batch)

    async def apply(self, batch: ReplayBatch) -> ReplaySummary:
        async with _archive_operation():
            return await self._replay.apply(batch)
