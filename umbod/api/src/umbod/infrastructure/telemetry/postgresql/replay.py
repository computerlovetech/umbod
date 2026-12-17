from hashlib import sha256
from typing import Any, Final

from psycopg import AsyncConnection

from umbod.core.telemetry.analytics import OwnedLog, UnownedLog
from umbod.core.telemetry.analytics.replay import (
    ReplayArchiveUnavailable,
    ReplayBatch,
    ReplayProjection,
    ReplaySummary,
    replay_summary,
)
from umbod.core.telemetry.analytics.write_models import LogArchiveSource

from ..values import from_microseconds, to_microseconds
from .database import PostgreSQLAnalyticsRuntime
from .writer import insert_log_rows

RETAINED_LOG: Final = (
    "signal = 'logs' AND received_at_us > "
    "(SELECT (extract(epoch FROM clock_timestamp()) * 1000000)::bigint - %s::numeric * 86400000000)"
)
_LOAD: Final = (
    "SELECT raw_payload, encoding, received_at_us, owner_id, payload_sha256 "
    "FROM analytics_raw_batches WHERE id = %s AND " + RETAINED_LOG
)
_UNAVAILABLE = "Archived log batch is unavailable"


class PostgreSQLReplayArchive:
    def __init__(self, runtime: PostgreSQLAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def read(self, batch: ReplayBatch) -> LogArchiveSource:
        async with self._runtime.connection() as connection:
            return await self._load(connection, batch, lock=False)

    async def replace(self, batch: ReplayBatch, project: ReplayProjection) -> ReplaySummary:
        async with self._runtime.connection() as connection:
            source = await self._load(connection, batch, lock=True)
            projection = project(source)
            summary = replay_summary(batch, projection)
            await connection.execute("DELETE FROM analytics_logs WHERE raw_batch_id = %s", (batch.batch_id,))
            await insert_log_rows(connection, projection.records, batch.batch_id)
            await self._check_retention(connection, batch, source)
            return summary

    async def _load(
        self, connection: AsyncConnection[dict[str, Any]], batch: ReplayBatch, *, lock: bool,
    ) -> LogArchiveSource:
        cursor = await connection.execute(
            _LOAD + " FOR UPDATE" if lock else _LOAD,
            (batch.batch_id, self._runtime.retention_days),
        )
        row = await cursor.fetchone()
        if row is None:
            raise ReplayArchiveUnavailable(_UNAVAILABLE)
        source = _validated_source(row)
        await self._check_retention(connection, batch, source)
        return source

    async def _check_retention(
        self, connection: AsyncConnection[dict[str, Any]], batch: ReplayBatch, source: LogArchiveSource,
    ) -> None:
        cursor = await connection.execute(
            "SELECT 1 FROM analytics_raw_batches WHERE id = %s AND received_at_us = %s AND " + RETAINED_LOG,
            (batch.batch_id, to_microseconds(source.received_at), self._runtime.retention_days),
        )
        if await cursor.fetchone() is None:
            raise ReplayArchiveUnavailable(_UNAVAILABLE)


def _validated_source(row: dict[str, Any]) -> LogArchiveSource:
    payload = row["raw_payload"]
    digest = row["payload_sha256"]
    if not isinstance(payload, bytes) or sha256(payload).hexdigest() != digest:
        raise ReplayArchiveUnavailable(_UNAVAILABLE)
    owner_id = row["owner_id"]
    try:
        return LogArchiveSource(
            raw_payload=payload,
            encoding=row["encoding"],
            received_at=from_microseconds(row["received_at_us"]),
            owner=UnownedLog(kind="unowned") if owner_id is None else OwnedLog(kind="owned", owner_id=owner_id),
        )
    except (ValueError, OverflowError):
        pass
    raise ReplayArchiveUnavailable(_UNAVAILABLE)
