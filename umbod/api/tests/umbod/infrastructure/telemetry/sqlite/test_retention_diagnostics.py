import asyncio
import json
import logging
from collections.abc import Callable
from pathlib import Path

import aiosqlite
import pytest

from umbod.config.app import AppConfig
from umbod.config.defaults import TELEMETRY_ANALYTICS_RAW_ARCHIVE_RETENTION_DAYS
from umbod.core.signals import Signal
from umbod.core.telemetry.analytics import TelemetryAnalyticsRuntime, TelemetryAnalyticsUnavailable
from umbod.infrastructure.telemetry.composition import (
    create_configured_analytics_runtime_with_schedule,
    create_sqlite_analytics_runtime_with_schedule,
)
from umbod.infrastructure.telemetry.sqlite.database import SqliteAnalyticsRuntime
from umbod.infrastructure.telemetry.sqlite.retention import utc_now
from umbod.infrastructure.telemetry.sqlite.retention_events import (
    ArchiveRetentionEvent,
    ArchiveRetentionOutcome,
)
from umbod.infrastructure.telemetry.sqlite.retention_worker import ArchiveRetentionSchedule, ArchiveRetentionWorker
from umbod.infrastructure.telemetry.sqlite.schema import ensure_schema
from umbod.logging import OpenTelemetryJsonFormatter


class ManualSweepSchedule:
    def __init__(self) -> None:
        self._now = 100.0
        self.delays: asyncio.Queue[float] = asyncio.Queue()
        self.resume = asyncio.Event()

    def now(self) -> float:
        return self._now

    def advance(self, elapsed: float) -> None:
        self._now += elapsed

    async def sleep(self, delay: float) -> None:
        self.delays.put_nowait(delay)
        await self.resume.wait()
        self.resume.clear()
        self.advance(delay)


class FailedReceivers:
    def __init__(self) -> None:
        self.names: list[str] = []

    def handles(self, receiver_name: str, error: Exception) -> None:
        self.names.append(receiver_name)


def _configured_runtime(path: Path, schedule: ArchiveRetentionSchedule) -> TelemetryAnalyticsRuntime:
    config = AppConfig.model_validate({
        "telemetry_analytics": {"enabled": True, "sqlite_path": str(path)},
    })
    return create_configured_analytics_runtime_with_schedule(config, schedule)


def _explicit_runtime(path: Path, schedule: ArchiveRetentionSchedule) -> TelemetryAnalyticsRuntime:
    return create_sqlite_analytics_runtime_with_schedule(path, (), schedule)


async def _seed_archive_with_expiry_blocked(path: Path) -> None:
    async with aiosqlite.connect(path) as connection:
        await connection.execute("BEGIN IMMEDIATE")
        await ensure_schema(connection)
        await connection.execute(
            "INSERT INTO analytics_raw_batches "
            "(raw_payload, encoding, received_at_us, owner_id) VALUES (?, ?, ?, ?)",
            (b"{}", "json", 0, "archive-owner"),
        )
        diagnostic = f"{path}: private-archive-payload".replace("'", "''")
        await connection.execute(
            "CREATE TRIGGER reject_expiry BEFORE DELETE ON analytics_raw_batches "
            f"BEGIN SELECT RAISE(ABORT, '{diagnostic}'); END"
        )
        await connection.commit()


async def _unblock_expiry(path: Path) -> None:
    async with aiosqlite.connect(path) as connection:
        await connection.execute("DROP TRIGGER reject_expiry")
        await connection.commit()


@pytest.mark.asyncio
async def test_worker_reports_failure_streaks_and_schedules_from_each_sweep_start() -> None:
    attempts = iter(((False, 7), (False, 65), (True, 41), (True, 0), (False, 3), (True, 11)))
    schedule = ManualSweepSchedule()
    events: list[ArchiveRetentionEvent] = []
    signal = Signal[ArchiveRetentionEvent](FailedReceivers())
    signal.connect("recording-observer", events.append)

    async def sweep() -> None:
        succeeded, elapsed = next(attempts)
        schedule.advance(elapsed)
        if not succeeded:
            raise TelemetryAnalyticsUnavailable("Sweep unavailable")

    worker = ArchiveRetentionWorker(sweep, signal, schedule, interval_seconds=3600, retry_seconds=60)
    task = asyncio.create_task(worker.run(await worker.sweep_once()))
    try:
        async with asyncio.timeout(5):
            for delay in (53, 0, 3559, 3600, 57, 3589):
                assert await schedule.delays.get() == delay
                schedule.resume.set()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert events == [
        ArchiveRetentionEvent(ArchiveRetentionOutcome.FAILURE, 1),
        ArchiveRetentionEvent(ArchiveRetentionOutcome.RECOVERY, 2),
        ArchiveRetentionEvent(ArchiveRetentionOutcome.FAILURE, 1),
        ArchiveRetentionEvent(ArchiveRetentionOutcome.RECOVERY, 1),
    ]


@pytest.mark.asyncio
async def test_failed_initial_sqlite_sweep_and_observer_leave_runtime_ready(tmp_path: Path) -> None:
    path = tmp_path / "analytics.sqlite3"
    await _seed_archive_with_expiry_blocked(path)
    schedule = ManualSweepSchedule()
    events: list[ArchiveRetentionEvent] = []
    failures = FailedReceivers()
    signal = Signal[ArchiveRetentionEvent](failures)

    def fail_receiver(event: ArchiveRetentionEvent) -> None:
        raise RuntimeError("receiver unavailable")

    signal.connect("failing-observer", fail_receiver)
    signal.connect("recording-observer", events.append)
    runtime = SqliteAnalyticsRuntime.with_retention_schedule(
        path,
        (),
        TELEMETRY_ANALYTICS_RAW_ARCHIVE_RETENTION_DAYS,
        utc_now,
        retention_events=signal,
        retention_schedule=schedule,
    )
    try:
        async with asyncio.timeout(5):
            await runtime.ensure_ready()
            assert events == [ArchiveRetentionEvent(ArchiveRetentionOutcome.FAILURE, 1)]
            async with runtime.ready_connection() as connection:
                async with connection.execute("SELECT id FROM analytics_raw_batches") as cursor:
                    assert await cursor.fetchone() is not None
            assert await schedule.delays.get() == 60
            await _unblock_expiry(path)
            schedule.resume.set()
            assert await schedule.delays.get() == 3600
    finally:
        await runtime.shutdown()

    assert events == [
        ArchiveRetentionEvent(ArchiveRetentionOutcome.FAILURE, 1),
        ArchiveRetentionEvent(ArchiveRetentionOutcome.RECOVERY, 1),
    ]
    assert failures.names == ["failing-observer", "failing-observer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("create_runtime", [_configured_runtime, _explicit_runtime])
async def test_sqlite_runtime_logs_only_safe_archive_retention_fields(
    create_runtime: Callable[[Path, ArchiveRetentionSchedule], TelemetryAnalyticsRuntime],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = tmp_path / "private-database-name.sqlite3"
    await _seed_archive_with_expiry_blocked(path)
    schedule = ManualSweepSchedule()
    logger_name = "umbod.telemetry.analytics.retention"
    caplog.set_level(logging.INFO, logger=logger_name)
    runtime = create_runtime(path, schedule)
    try:
        async with asyncio.timeout(5):
            await runtime.ensure_ready()
            await schedule.delays.get()
            await _unblock_expiry(path)
            schedule.resume.set()
            await schedule.delays.get()
    finally:
        await runtime.shutdown()

    formatter = OpenTelemetryJsonFormatter("umbod")
    serialized = [formatter.format(record) for record in caplog.records if record.name == logger_name]
    for value in serialized:
        assert str(path) not in value
        assert "private-archive-payload" not in value
        assert "IntegrityError" not in value
    failure, recovery = map(json.loads, serialized)
    shared_attributes = {
        "event.name": "telemetry.analytics.archive_retention",
        "logger.name": logger_name,
        "component": "sqlite_analytics",
        "operation": "archive_retention",
        "retention.failed_attempts": 1,
    }
    assert failure["severity_text"] == "WARNING"
    assert failure["attributes"] == {**shared_attributes, "outcome": "failure", "reason": "analytics_unavailable"}
    assert recovery["severity_text"] == "INFO"
    assert recovery["attributes"] == {**shared_attributes, "outcome": "recovery"}
