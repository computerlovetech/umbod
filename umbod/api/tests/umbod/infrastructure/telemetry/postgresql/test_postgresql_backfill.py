import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from umbod.core.telemetry.adapters.otlp_normalization import normalize_archived_logs
from umbod.core.telemetry.analytics.backfill import (
    BackfillSelectionLimitExceeded,
    BackfillWindow,
    LogArchiveBackfillStore,
)
from umbod.core.telemetry.analytics.replay import (
    LogArchiveReplay,
    ReplayArchiveUnavailable,
    ReplayBatch,
    ReplayNormalizationFailed,
    ReplaySummary,
)
from umbod.infrastructure.telemetry.postgresql.backfill import PostgreSQLLogArchiveBackfill
from umbod.infrastructure.telemetry.postgresql.database import PostgreSQLAnalyticsRuntime
from umbod.infrastructure.telemetry.postgresql.replay import PostgreSQLReplayArchive
from umbod.infrastructure.telemetry.values import to_microseconds

pytestmark = pytest.mark.asyncio

_PAYLOAD = b'{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"eventName":"codex.skill_invocation"}]}]}]}'


@pytest.fixture
def store(pg_runtime: PostgreSQLAnalyticsRuntime) -> LogArchiveBackfillStore:
    replay = LogArchiveReplay(PostgreSQLReplayArchive(pg_runtime), normalize_archived_logs)
    return PostgreSQLLogArchiveBackfill(pg_runtime, replay)


async def _archive(
    runtime: PostgreSQLAnalyticsRuntime, received: datetime, *, signal: str = "logs", payload: bytes = _PAYLOAD,
) -> ReplayBatch:
    async with runtime.connection() as connection:
        cursor = await connection.execute(
            "INSERT INTO analytics_raw_batches "
            "(raw_payload, encoding, received_at_us, owner_id, signal, payload_sha256) "
            "VALUES (%s, 'json', %s, 'trusted', %s, %s) RETURNING id",
            (payload, to_microseconds(received), signal, sha256(payload).hexdigest()),
        )
        row, = await cursor.fetchall()
        return ReplayBatch(batch_id=row["id"])


async def test_selection_bounds_orders_and_limits_only_retained_logs(
    pg_runtime: PostgreSQLAnalyticsRuntime, store: LogArchiveBackfillStore,
) -> None:
    end = datetime.now(timezone.utc)
    start = end - timedelta(minutes=5)
    later = await _archive(pg_runtime, start + timedelta(microseconds=1))
    first = await _archive(pg_runtime, start, payload=b"not parsed during selection")
    second = await _archive(pg_runtime, start)
    await _archive(pg_runtime, end)
    await _archive(pg_runtime, start - timedelta(microseconds=1))
    await _archive(pg_runtime, start, signal="metrics")
    window = BackfillWindow(start=start, end=end, limit=3)

    assert await store.select(window) == (first, second, later)
    assert isinstance(await store.select(BackfillWindow(start=start, end=end, limit=2)), BackfillSelectionLimitExceeded)


@pytest.mark.parametrize("reason", ["traces", "expired", "tampered"])
async def test_unavailable_batches_cannot_be_previewed_or_applied(
    pg_runtime: PostgreSQLAnalyticsRuntime, store: LogArchiveBackfillStore, reason: str,
) -> None:
    now = datetime.now(timezone.utc)
    received = now - timedelta(days=pg_runtime.retention_days, minutes=1) if reason == "expired" else now
    batch = await _archive(pg_runtime, received, signal="traces" if reason == "traces" else "logs")
    if reason == "tampered":
        async with pg_runtime.connection() as connection:
            await connection.execute(
                "UPDATE analytics_raw_batches SET raw_payload = %s WHERE id = %s", (_PAYLOAD + b" ", batch.batch_id),
            )
    else:
        window = BackfillWindow(start=received, end=now + timedelta(seconds=1), limit=1)
        assert await store.select(window) == ()

    for operation in (store.preview, store.apply):
        with pytest.raises(ReplayArchiveUnavailable, match=r"^Archived log batch is unavailable$") as caught:
            await operation(batch)
        assert caught.value.__context__ is None


async def test_malformed_payload_is_not_disclosed(
    pg_runtime: PostgreSQLAnalyticsRuntime, store: LogArchiveBackfillStore,
) -> None:
    batch = await _archive(pg_runtime, datetime.now(timezone.utc), payload=b"private-marker")

    with pytest.raises(ReplayNormalizationFailed, match=r"^Archived log normalization failed$") as caught:
        await store.apply(batch)
    assert caught.value.__context__ is None


async def test_concurrent_replays_replace_only_selected_logs_once(
    pg_runtime: PostgreSQLAnalyticsRuntime, store: LogArchiveBackfillStore,
) -> None:
    now = datetime.now(timezone.utc)
    batch = await _archive(pg_runtime, now)
    other = await _archive(pg_runtime, now)
    async with pg_runtime.connection() as connection:
        await connection.execute(
            "INSERT INTO analytics_logs (occurred_at_us, event_name, raw_batch_id, raw_record_index) "
            "VALUES (0, 'prior', %s, 0), (0, 'prior', %s, 0)", (batch.batch_id, other.batch_id),
        )

    summaries = await asyncio.gather(store.apply(batch), store.preview(batch), store.apply(batch))

    assert summaries == [ReplaySummary(batch_id=batch.batch_id, received_at=now, record_count=1)] * 3
    async with pg_runtime.connection() as connection:
        cursor = await connection.execute(
            "SELECT raw_batch_id, raw_record_index, owner_id FROM analytics_logs ORDER BY raw_batch_id"
        )
        assert await cursor.fetchall() == [
            {"raw_batch_id": batch.batch_id, "raw_record_index": 0, "owner_id": "trusted"},
            {"raw_batch_id": other.batch_id, "raw_record_index": 0, "owner_id": None},
        ]


async def test_expiry_during_replacement_rolls_back_prior_projection(
    pg_runtime: PostgreSQLAnalyticsRuntime, store: LogArchiveBackfillStore,
) -> None:
    batch = await _archive(pg_runtime, datetime.now(timezone.utc))
    async with pg_runtime.connection() as connection:
        await connection.execute(
            "INSERT INTO analytics_logs (occurred_at_us, event_name, raw_batch_id, raw_record_index) "
            "VALUES (0, 'prior', %s, 0)", (batch.batch_id,),
        )
        await connection.execute(
            "CREATE FUNCTION expire_replayed_batch() RETURNS trigger LANGUAGE plpgsql AS $$ "
            "BEGIN UPDATE analytics_raw_batches SET received_at_us = 0 WHERE id = NEW.raw_batch_id; "
            "RETURN NEW; END; $$"
        )
        await connection.execute(
            "CREATE TRIGGER expire_batch AFTER INSERT ON analytics_logs "
            "FOR EACH ROW EXECUTE FUNCTION expire_replayed_batch()"
        )

    await store.preview(batch)
    with pytest.raises(ReplayArchiveUnavailable):
        await store.apply(batch)

    async with pg_runtime.connection() as connection:
        cursor = await connection.execute("SELECT event_name FROM analytics_logs WHERE raw_batch_id = %s", (batch.batch_id,))
        assert await cursor.fetchall() == [{"event_name": "prior"}]
