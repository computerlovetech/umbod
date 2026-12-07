import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol

from umbod.core.signals import SignalPublisher
from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable

from .retention_events import ArchiveRetentionEvent, ArchiveRetentionOutcome


class ArchiveRetentionSchedule(Protocol):
    def now(self) -> float: ...

    async def sleep(self, delay: float) -> None: ...


class _AsyncioArchiveRetentionSchedule:
    def now(self) -> float:
        return asyncio.get_running_loop().time()

    async def sleep(self, delay: float) -> None:
        await asyncio.sleep(delay)


ASYNCIO_ARCHIVE_RETENTION_SCHEDULE: ArchiveRetentionSchedule = _AsyncioArchiveRetentionSchedule()


class ArchiveRetentionWorker:
    def __init__(
        self,
        sweep: Callable[[], Awaitable[None]],
        events: SignalPublisher[ArchiveRetentionEvent],
        schedule: ArchiveRetentionSchedule,
        *,
        interval_seconds: float,
        retry_seconds: float,
    ) -> None:
        self._sweep = sweep
        self._events = events
        self._schedule = schedule
        self._interval_seconds = interval_seconds
        self._retry_seconds = retry_seconds
        self._failed_sweeps = 0

    async def sweep_once(self) -> float:
        started_at = self._schedule.now()
        try:
            await self._sweep()
        except TelemetryAnalyticsUnavailable:
            self._failed_sweeps += 1
            if self._failed_sweeps == 1:
                self._events.send(ArchiveRetentionEvent(ArchiveRetentionOutcome.FAILURE, 1))
            return started_at + self._retry_seconds
        if self._failed_sweeps:
            failed_sweeps, self._failed_sweeps = self._failed_sweeps, 0
            self._events.send(ArchiveRetentionEvent(ArchiveRetentionOutcome.RECOVERY, failed_sweeps))
        return started_at + self._interval_seconds

    async def run(self, next_sweep: float) -> None:
        while True:
            await self._schedule.sleep(max(0, next_sweep - self._schedule.now()))
            next_sweep = await self.sweep_once()
