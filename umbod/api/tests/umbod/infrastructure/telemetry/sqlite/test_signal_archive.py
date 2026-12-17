from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Literal

import aiosqlite
import pytest

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics import ArchivedSignalBatch, OwnedLog, TelemetryAnalyticsUnavailable
from umbod.infrastructure.telemetry.sqlite.database import SqliteAnalyticsRuntime
from umbod.infrastructure.telemetry.retention_logging import create_archive_retention_signal
from umbod.infrastructure.telemetry.sqlite.schema import APPLICATION_ID
from umbod.infrastructure.telemetry.values import to_microseconds

pytestmark = pytest.mark.asyncio

_RECEIVED = datetime(2026, 3, 1, 12, 14, 15, 123456, tzinfo=timezone.utc)
_OWNER = OwnedLog(kind="owned", owner_id="trusted-owner")


@asynccontextmanager
async def _open_runtime(path: Path, now: datetime) -> AsyncIterator[SqliteAnalyticsRuntime]:
    runtime = SqliteAnalyticsRuntime.with_retention(
        path, (), raw_archive_retention_days=1, clock=lambda: now,
        retention_events=create_archive_retention_signal(),
    )
    try:
        await runtime.ensure_ready()
        yield runtime
    finally:
        await runtime.shutdown()


@pytest.mark.parametrize(("signal", "encoding", "payload"), [
    (TelemetrySignal.METRICS, "json", b' { "resourceMetrics": [] }\n'),
    (TelemetrySignal.TRACES, "protobuf", b"\x0a\x00\xff"),
])
async def test_signal_survives_reopen_until_retention_boundary(
    tmp_path: Path, signal: Literal[TelemetrySignal.METRICS, TelemetrySignal.TRACES],
    encoding: Literal["json", "protobuf"], payload: bytes,
) -> None:
    path = tmp_path / "signals.sqlite3"
    batch = ArchivedSignalBatch(
        signal=signal, encoding=encoding, raw_payload=payload, received_at=_RECEIVED, owner=_OWNER,
    )
    async with _open_runtime(path, _RECEIVED) as runtime:
        await runtime.create_writer().append_signal(batch)

    expiry = _RECEIVED + timedelta(days=1)
    async with _open_runtime(path, expiry - timedelta(microseconds=1)) as runtime:
        async with runtime.connection() as connection:
            async with connection.execute(
                "SELECT signal, encoding, raw_payload, received_at_us, owner_id, payload_sha256, projection_state "
                "FROM analytics_raw_batches"
            ) as cursor:
                assert [tuple(row) for row in await cursor.fetchall()] == [
                    (signal.value, encoding, payload, to_microseconds(_RECEIVED), _OWNER.owner_id,
                     sha256(payload).hexdigest(), "pending"),
                ]
            async with connection.execute("SELECT * FROM analytics_logs") as cursor:
                assert await cursor.fetchall() == []

    async with _open_runtime(path, expiry) as runtime:
        async with runtime.connection() as connection:
            async with connection.execute("SELECT * FROM analytics_raw_batches") as cursor:
                assert await cursor.fetchall() == []


async def test_failed_signal_insert_rolls_back_without_exposing_database_details(tmp_path: Path) -> None:
    async with _open_runtime(tmp_path / "signals.sqlite3", _RECEIVED) as runtime:
        async with runtime.connection() as connection:
            await connection.execute(
                "CREATE TRIGGER reject_batch AFTER INSERT ON analytics_raw_batches "
                "BEGIN SELECT RAISE(FAIL, 'private database details'); END"
            )
        batch = ArchivedSignalBatch(
            signal=TelemetrySignal.TRACES, encoding="json", raw_payload=b"{}", received_at=_RECEIVED, owner=_OWNER,
        )

        with pytest.raises(TelemetryAnalyticsUnavailable, match=r"^Telemetry analytics is unavailable$"):
            await runtime.create_writer().append_signal(batch)

        async with runtime.connection() as connection:
            async with connection.execute("SELECT * FROM analytics_raw_batches") as cursor:
                assert await cursor.fetchall() == []


async def test_version_four_migration_preserves_archive_identity_and_log_links(tmp_path: Path) -> None:
    path = tmp_path / "signals.sqlite3"
    async with aiosqlite.connect(path) as connection:
        await connection.executescript(
            f"PRAGMA application_id = {APPLICATION_ID}; PRAGMA user_version = 4;"
            "CREATE TABLE analytics_raw_batches (id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "
            "raw_payload BLOB NOT NULL, encoding TEXT NOT NULL, received_at_us INTEGER NOT NULL, owner_id TEXT);"
            "CREATE TABLE analytics_logs (occurred_at_us INTEGER NOT NULL, owner_id TEXT, source TEXT, "
            "event_name TEXT, severity TEXT, session_id TEXT, tool_name TEXT, activity_kind TEXT, outcome TEXT, "
            "normalization_json TEXT, raw_batch_id INTEGER, raw_record_index INTEGER);"
            "CREATE UNIQUE INDEX analytics_logs_raw_record ON analytics_logs (raw_batch_id, raw_record_index);"
            "INSERT INTO analytics_logs (occurred_at_us, raw_batch_id, raw_record_index) VALUES (0, 42, 3);"
        )
        await connection.execute(
            "INSERT INTO analytics_raw_batches VALUES (42, ?, 'json', ?, ?)",
            (b"{}", to_microseconds(_RECEIVED), _OWNER.owner_id),
        )
        await connection.commit()

    async with _open_runtime(path, _RECEIVED) as runtime:
        async with runtime.connection() as connection:
            async with connection.execute("PRAGMA user_version") as cursor:
                assert (await cursor.fetchone())[0] == 7
            async with connection.execute(
                "SELECT id, raw_record_index, raw_payload, signal, payload_sha256, projection_state, batches.owner_id "
                "FROM analytics_raw_batches AS batches JOIN analytics_logs ON id = raw_batch_id"
            ) as cursor:
                assert tuple(await cursor.fetchone()) == (42, 3, b"{}", "logs", None, "pending", _OWNER.owner_id)
