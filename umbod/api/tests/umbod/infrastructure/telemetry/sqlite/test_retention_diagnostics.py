import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path

import aiosqlite
import pytest

from umbod.config.app import AppConfig
from umbod.core.signals import Signal
from umbod.core.telemetry.analytics import TelemetryAnalyticsRuntime
from umbod.infrastructure.telemetry.composition import (
    create_configured_analytics_runtime,
    create_sqlite_analytics_runtime,
)
from umbod.infrastructure.telemetry.sqlite import database
from umbod.infrastructure.telemetry.sqlite.database import SqliteAnalyticsRuntime
from umbod.infrastructure.telemetry.sqlite.retention_events import (
    ArchiveRetentionEvent,
    ArchiveRetentionOutcome,
)
from umbod.logging import OpenTelemetryJsonFormatter


class SweepSchedule:
    def __init__(self) -> None:
        self.delays: asyncio.Queue[float] = asyncio.Queue()
        self.resume = asyncio.Event()

    async def sleep(self, delay: float) -> None:
        self.delays.put_nowait(delay)
        await self.resume.wait()
        self.resume.clear()


class FailedReceivers:
    def __init__(self) -> None:
        self.names: list[str] = []

    def handles(self, receiver_name: str, error: Exception) -> None:
        self.names.append(receiver_name)


def _configured_runtime(path: Path) -> TelemetryAnalyticsRuntime:
    return create_configured_analytics_runtime(AppConfig.model_validate({
        "telemetry_analytics": {"enabled": True, "sqlite_path": str(path)},
    }))


def _explicit_runtime(path: Path) -> TelemetryAnalyticsRuntime:
    return create_sqlite_analytics_runtime(path, ())


@pytest.mark.asyncio
async def test_failure_streaks_preserve_readiness_and_switch_between_retry_and_normal_schedule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcomes = iter((False, False, True, True, False, True))
    schedule = SweepSchedule()
    events: list[ArchiveRetentionEvent] = []
    failures = FailedReceivers()
    signal = Signal[ArchiveRetentionEvent](failures)

    async def sweep(connection: aiosqlite.Connection, cutoff_us: int) -> None:
        if not next(outcomes):
            raise sqlite3.OperationalError("private path and archive payload")

    def fail_receiver(event: ArchiveRetentionEvent) -> None:
        raise RuntimeError("receiver unavailable")

    monkeypatch.setattr(database, "expire_raw_archives", sweep)
    monkeypatch.setattr(database, "sleep", schedule.sleep)
    signal.connect("failing-observer", fail_receiver)
    signal.connect("recording-observer", events.append)
    runtime = SqliteAnalyticsRuntime(tmp_path / "analytics.sqlite3", (), retention_events=signal)
    try:
        async with asyncio.timeout(5):
            await runtime.ensure_ready()
            async with runtime.ready_connection():
                assert events == [ArchiveRetentionEvent(ArchiveRetentionOutcome.FAILURE, 1)]
            for index, expected in enumerate((60, 60, 3600, 3600, 60, 3600)):
                if index:
                    schedule.resume.set()
                assert await schedule.delays.get() == pytest.approx(expected, abs=5)
    finally:
        await runtime.shutdown()

    assert events == [
        ArchiveRetentionEvent(ArchiveRetentionOutcome.FAILURE, 1),
        ArchiveRetentionEvent(ArchiveRetentionOutcome.RECOVERY, 2),
        ArchiveRetentionEvent(ArchiveRetentionOutcome.FAILURE, 1),
        ArchiveRetentionEvent(ArchiveRetentionOutcome.RECOVERY, 1),
    ]
    assert failures.names == ["failing-observer"] * 4


@pytest.mark.asyncio
@pytest.mark.parametrize("create_runtime", [_configured_runtime, _explicit_runtime])
async def test_sqlite_runtime_logs_only_safe_archive_retention_fields(
    create_runtime: Callable[[Path], TelemetryAnalyticsRuntime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = tmp_path / "private-database-name.sqlite3"
    schedule = SweepSchedule()
    outcomes = iter((False, True))

    async def sweep(connection: aiosqlite.Connection, cutoff_us: int) -> None:
        if not next(outcomes):
            raise sqlite3.OperationalError(f"{path}: private-archive-payload")

    monkeypatch.setattr(database, "expire_raw_archives", sweep)
    monkeypatch.setattr(database, "sleep", schedule.sleep)
    logger_name = "umbod.telemetry.analytics.retention"
    caplog.set_level(logging.INFO, logger=logger_name)
    runtime = create_runtime(path)
    try:
        async with asyncio.timeout(5):
            await runtime.ensure_ready()
            await schedule.delays.get()
            schedule.resume.set()
            await schedule.delays.get()
    finally:
        await runtime.shutdown()

    formatter = OpenTelemetryJsonFormatter("umbod")
    serialized = [formatter.format(record) for record in caplog.records if record.name == logger_name]
    for value in serialized:
        assert str(path) not in value
        assert "private-archive-payload" not in value
        assert "OperationalError" not in value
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
