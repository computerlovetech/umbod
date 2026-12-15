import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from enum import Enum, auto
from math import inf, isfinite
from threading import Lock
from time import monotonic

import anyio

from umbod.core.signals import Signal

from ..models import AccessObservation
from ..ports import AccessLogObserver


type AccessLogOffload = Callable[[Callable[[], bool], anyio.CapacityLimiter], Awaitable[bool]]


async def offload_access_log_write(action: Callable[[], bool], limiter: anyio.CapacityLimiter) -> bool:
    return await anyio.to_thread.run_sync(action, abandon_on_cancel=True, limiter=limiter)


class AccessLogLoss(Enum):
    OBSERVATION = auto()
    QUEUE_FULL = auto()
    NOT_ACCEPTING = auto()
    WRITE_FAILED = auto()
    SHUTDOWN_DISCARDED = auto()
    WRITE_UNCONFIRMED = auto()


class _WriteAttempt:
    def __init__(
        self, observer: AccessLogObserver, observation: AccessObservation, can_start: Callable[[], bool],
    ) -> None:
        self._observer = observer
        self._observation = observation
        self._can_start = can_start
        self._lock = Lock()
        self._started = False
        self._abandoned = False

    def write(self) -> bool:
        with self._lock:
            if self._abandoned or not self._can_start():
                return False
            self._started = True
        self._observer.observe(self._observation)
        return True

    def abandon(self) -> AccessLogLoss:
        with self._lock:
            self._abandoned = True
            return AccessLogLoss.WRITE_UNCONFIRMED if self._started else AccessLogLoss.SHUTDOWN_DISCARDED


class QueuedAccessLog:
    def __init__(
        self, observer: AccessLogObserver, *, offload: AccessLogOffload, capacity: int, drain_timeout: float,
    ) -> None:
        if capacity < 1:
            raise ValueError("Access log queue capacity must be positive")
        if not isfinite(drain_timeout) or drain_timeout < 0:
            raise ValueError("Access log drain timeout must be finite and nonnegative")
        self._observer = observer
        self._offload = offload
        self._capacity = capacity
        self._drain_timeout = drain_timeout
        self._drain_deadline = inf
        self._losses: Counter[AccessLogLoss] = Counter()
        self._queue = asyncio.Queue[AccessObservation](maxsize=capacity)
        self._running = False
        self._accepting = False
        self._observations = Signal[AccessObservation](self)
        self._observations.connect("http.access.enqueue", self._enqueue)

    def observe(self, observation: AccessObservation) -> None:
        self._observations.send(observation)

    def handles(self, receiver_name: str, error: Exception) -> None:
        del receiver_name, error
        self.observation_failed()

    def observation_failed(self) -> None:
        self._losses[AccessLogLoss.OBSERVATION] += 1

    def loss_count(self, reason: AccessLogLoss) -> int:
        return self._losses[reason]

    def _enqueue(self, observation: AccessObservation) -> None:
        if not self._accepting:
            self._losses[AccessLogLoss.NOT_ACCEPTING] += 1
            return
        try:
            self._queue.put_nowait(observation)
        except asyncio.QueueFull:
            self._losses[AccessLogLoss.QUEUE_FULL] += 1

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        if self._running:
            raise RuntimeError("Access log delivery is already running")
        self._running = True
        self._accepting = True
        self._drain_deadline = inf
        self._queue = asyncio.Queue(maxsize=self._capacity)
        worker = asyncio.create_task(self._deliver(), name="http-access-log-writer")
        try:
            yield
        finally:
            try:
                await self._shutdown(worker)
            finally:
                self._running = False

    async def _deliver(self) -> None:
        limiter = anyio.CapacityLimiter(1)
        while True:
            try:
                observation = await self._queue.get()
            except asyncio.QueueShutDown:
                return
            attempt = _WriteAttempt(self._observer, observation, self._can_start_write)
            try:
                if not self._can_start_write() or not await self._offload(attempt.write, limiter):
                    self._losses[AccessLogLoss.SHUTDOWN_DISCARDED] += 1
                    return
            except asyncio.CancelledError:
                self._losses[attempt.abandon()] += 1
                raise
            except Exception:
                self._losses[AccessLogLoss.WRITE_FAILED] += 1
            finally:
                self._queue.task_done()

    def _can_start_write(self) -> bool:
        return monotonic() < self._drain_deadline

    async def _shutdown(self, worker: asyncio.Task[None]) -> None:
        self._accepting = False
        self._drain_deadline = monotonic() + self._drain_timeout
        self._queue.shutdown()
        try:
            await asyncio.wait((worker,), timeout=max(0, self._drain_deadline - monotonic()))
        finally:
            self._losses[AccessLogLoss.SHUTDOWN_DISCARDED] += self._queue.qsize()
            self._queue.shutdown(immediate=True)
            if not worker.done():
                worker.cancel()
                with anyio.CancelScope(shield=True):
                    await asyncio.wait((worker,))
            if not worker.cancelled():
                worker.result()
