import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from umbod.core.diagnostics import ApplicationFailure
from umbod.core.persistence import PersistenceBusyError
from umbod.core.signals import SignalPublisher

from .discovery_diagnostics import DiscoverySweepFailureReason, DiscoverySweepStage, discovery_sweep_failure


@dataclass(frozen=True)
class ConnectorDiscoveryScheduleOptions:
    refresh_interval_seconds: float
    jitter_ratio: float
    maximum_backoff_seconds: float


class ConnectorDiscoverySchedule:
    def __init__(
        self,
        options: ConnectorDiscoveryScheduleOptions,
        monotonic_clock: Callable[[], float],
        random_source: Callable[[], float],
    ) -> None:
        self._options = options
        self._clock = monotonic_clock
        self._random = random_source
        self._next_due: dict[str, float] = {}
        self._failures: dict[str, int] = {}

    def is_due(self, connector_id: str, now: float) -> bool:
        return self._next_due.get(connector_id, 0) <= now

    def record_success(self, connector_id: str) -> None:
        self._failures.pop(connector_id, None)
        self._schedule(connector_id, self._options.refresh_interval_seconds)

    def record_failure(self, connector_id: str) -> int:
        failures = self._failures.get(connector_id, 0) + 1
        self._failures[connector_id] = failures
        cap = self._options.maximum_backoff_seconds
        try:
            delay = min(cap, math.ldexp(self._options.refresh_interval_seconds, failures - 1))
        except OverflowError:
            delay = cap
        self._schedule(connector_id, delay)
        return failures

    def forget(self, connector_id: str) -> None:
        self._next_due.pop(connector_id, None)
        self._failures.pop(connector_id, None)

    def now(self) -> float:
        return self._clock()

    def _schedule(self, connector_id: str, delay: float) -> None:
        jitter = delay * self._options.jitter_ratio * ((self._random() * 2) - 1)
        self._next_due[connector_id] = self._clock() + max(0, delay + jitter)


class PeriodicDiscoveryRunner:
    def __init__(
        self,
        refresh_interval_seconds: float,
        list_connector_ids: Callable[[], Awaitable[tuple[str, ...]]],
        refresh_listed: Callable[[tuple[str, ...], bool], Awaitable[None]],
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        self._refresh_interval_seconds = refresh_interval_seconds
        self._list_connector_ids = list_connector_ids
        self._refresh_listed = refresh_listed
        self._application_failures = application_failures
        self._stopped = asyncio.Event()
        self._wake_up = asyncio.Event()
        self._unreported_diagnostics = 0

    @property
    def unreported_diagnostics(self) -> int:
        return self._unreported_diagnostics

    async def run(self) -> None:
        self._stopped.clear()
        force = True
        failure_streak = False
        while not self._stopped.is_set():
            failure_streak = await self._sweep(force, failure_streak)
            force = False
            if not self._stopped.is_set():
                await self._wait_for_tick()

    async def _sweep(self, force: bool, failure_streak: bool) -> bool:
        stage = DiscoverySweepStage.CONNECTOR_LISTING
        try:
            connector_ids = await self._list_connector_ids()
            stage = DiscoverySweepStage.SWEEP
            await self._refresh_listed(connector_ids, force)
        except PersistenceBusyError:
            if not failure_streak:
                self._report(stage, DiscoverySweepFailureReason.PERSISTENCE_BUSY)
            return True
        except Exception:
            self._report(stage, DiscoverySweepFailureReason.UNEXPECTED_TASK_EXIT)
            raise
        return False

    async def _wait_for_tick(self) -> None:
        self._wake_up.clear()
        try:
            timer = asyncio.get_running_loop().call_later(self._refresh_interval_seconds, self._wake_up.set)
            try:
                await self._wake_up.wait()
            finally:
                timer.cancel()
        except Exception:
            self._report(DiscoverySweepStage.WAIT_FOR_TICK, DiscoverySweepFailureReason.UNEXPECTED_TASK_EXIT)
            raise

    def _report(self, stage: DiscoverySweepStage, reason: DiscoverySweepFailureReason) -> None:
        try:
            self._application_failures.send(discovery_sweep_failure(stage, reason))
        except Exception:
            self._unreported_diagnostics += 1

    def stop(self) -> None:
        self._stopped.set()
        self._wake_up.set()
