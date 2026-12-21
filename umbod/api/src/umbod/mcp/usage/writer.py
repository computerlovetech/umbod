import asyncio

import anyio
from pydantic_core import PydanticSerializationError

from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.usage.models import UsageBatch, UsageRecord
from umbod.core.usage.otel import serialize_usage_otel
from umbod.core.usage.ports import UsageWriter

from .ports import MonotonicClock, UsageCollectionSettings, UsageSleeper
from .statistics import UsageDropReason, UsageObservations, UsageStatistics, UsageWriteExhaustion, UsageWriteFailure


class UsageWriteBehind:
    def __init__(
        self, settings: UsageCollectionSettings, writer: UsageWriter,
        observations: UsageObservations, monotonic: MonotonicClock,
        sleep: UsageSleeper,
    ) -> None:
        self._settings = settings
        self._writer = writer
        self._observations = observations
        self._monotonic = monotonic
        self._sleep = sleep
        self._queue: asyncio.Queue[UsageRecord] = asyncio.Queue(maxsize=settings.queue_capacity)
        self._worker: asyncio.Task[None] | None = None
        self._accepting = False
        self._inflight: list[UsageRecord] = []

    @property
    def statistics(self) -> UsageStatistics:
        return self._observations.statistics

    @property
    def running(self) -> bool:
        return self._worker is not None and not self._worker.done()

    def start(self) -> None:
        if self._worker is not None or not self._settings.enabled:
            return
        self._accepting = True
        self._worker = asyncio.create_task(self._run(), name='mcp-usage-writer')

    def enqueue(self, record: UsageRecord) -> None:
        if not self._accepting:
            self._observations.drop(UsageDropReason.SHUTDOWN, 1)
            return
        try:
            size = len(serialize_usage_otel(record).encode('utf-8')) + len(record.tool.model_dump_json().encode('utf-8'))
        except (PydanticSerializationError, UnicodeEncodeError):
            self.projection_failed()
            return
        if size > self._settings.max_record_bytes:
            self._observations.drop(UsageDropReason.OVERSIZED, 1)
            return
        try:
            self._queue.put_nowait(record)
        except asyncio.QueueFull:
            self._observations.drop(UsageDropReason.OVERFLOW, 1)
            return
        self._observations.accept()

    def projection_failed(self) -> None:
        self._observations.drop(UsageDropReason.PROJECTION, 1)

    async def stop(self) -> None:
        self._accepting = False
        worker = self._worker
        if worker is None:
            return
        budget = self._settings.shutdown_timeout_seconds
        deadline = asyncio.get_running_loop().time() + budget
        drain_deadline = deadline - min(1.0, budget / 2)
        cancellations: list[asyncio.CancelledError] = []
        try:
            await self._wait_for_drain(worker, drain_deadline)
        except asyncio.CancelledError as error:
            cancellations.append(error)
        finally:
            try:
                within_budget = await _settle_worker(worker, deadline, cancellations)
            finally:
                if worker.done() and self._worker is worker:
                    self._worker = None
                    self._discard_queued_records()
        if not within_budget:
            raise TimeoutError("Usage writer cleanup exceeded the shutdown deadline")

    async def _wait_for_drain(self, worker: asyncio.Task[None], deadline: float) -> None:
        drained = asyncio.create_task(self._queue.join())
        try:
            await asyncio.wait((drained, worker), timeout=_remaining(deadline), return_when=asyncio.FIRST_COMPLETED)
        finally:
            drained.cancel()
            with anyio.CancelScope(shield=True):
                await asyncio.wait((drained,))

    def _discard_queued_records(self) -> None:
        count = self._queue.qsize()
        for _ in range(count):
            self._queue.get_nowait()
            self._queue.task_done()
        self._observations.drop(UsageDropReason.SHUTDOWN, count)

    async def _run(self) -> None:
        try:
            while True:
                try:
                    async with asyncio.timeout(self._settings.flush_interval_seconds):
                        first = await self._queue.get()
                except TimeoutError:
                    continue
                self._inflight.append(first)
                deadline = self._monotonic() + self._settings.flush_interval_seconds
                while len(self._inflight) < self._settings.batch_size:
                    remaining = deadline - self._monotonic()
                    if remaining <= 0:
                        break
                    try:
                        record = self._queue.get_nowait()
                    except asyncio.QueueEmpty:
                        try:
                            async with asyncio.timeout(remaining):
                                record = await self._queue.get()
                        except TimeoutError:
                            break
                    self._inflight.append(record)
                exhaustion = await self._write(UsageBatch(records=tuple(self._inflight)))
                if exhaustion is None:
                    self._observations.persist(len(self._inflight))
                else:
                    self._observations.write_exhausted(exhaustion)
                self._finish_inflight()
        finally:
            self._accepting = False
            self._observations.drop(UsageDropReason.SHUTDOWN, len(self._inflight))
            self._finish_inflight()
            self._discard_queued_records()

    def _finish_inflight(self) -> None:
        for _ in self._inflight:
            self._queue.task_done()
        self._inflight.clear()

    async def _write(self, batch: UsageBatch) -> UsageWriteExhaustion | None:
        max_retries = self._settings.max_retries
        retries = 0
        started = self._monotonic()
        while True:
            timeout_seconds = self._settings.write_timeout_seconds
            timeout = asyncio.timeout(timeout_seconds)
            try:
                async with timeout:
                    await self._writer.append_usage(batch)
            except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, TimeoutError) as error:
                if isinstance(error, TimeoutError) and not timeout.expired():
                    raise
                if retries >= max_retries:
                    elapsed = self._monotonic() - started
                    return UsageWriteExhaustion(
                        failure=_write_failure(error),
                        batch_size=len(batch.records),
                        attempts=retries + 1,
                        elapsed_ms=max(0, round(1000 * elapsed)),
                        timeout_ms=round(1000 * timeout_seconds),
                    )
            else:
                return None
            await self._sleep(0.25 * 4**retries)
            retries += 1


def _write_failure(
    error: PersistenceBusyError | PersistenceDecodingError | PersistenceOperationError | TimeoutError,
) -> UsageWriteFailure:
    if isinstance(error, PersistenceBusyError):
        return UsageWriteFailure.BUSY
    if isinstance(error, PersistenceDecodingError):
        return UsageWriteFailure.DECODING
    if isinstance(error, PersistenceOperationError):
        return UsageWriteFailure.OPERATION
    return UsageWriteFailure.TIMEOUT


def _remaining(deadline: float) -> float:
    return max(0, deadline - asyncio.get_running_loop().time())


async def _settle_worker(
    worker: asyncio.Task[None], deadline: float, cancellations: list[asyncio.CancelledError],
) -> bool:
    if not worker.done():
        worker.cancel()
    within_budget = True
    with anyio.CancelScope(shield=True):
        while not worker.done():
            try:
                finished, _ = await asyncio.wait((worker,), timeout=_remaining(deadline) if within_budget else None)
                within_budget = within_budget and bool(finished) and _remaining(deadline) > 0
            except asyncio.CancelledError as error:
                if not cancellations:
                    cancellations.append(error)
        if not worker.cancelled():
            failure = worker.exception()
            if failure is not None:
                if not cancellations or not isinstance(failure, Exception):
                    raise failure
                cancellations[0].add_note("Usage worker cleanup failed during cancellation")
    if cancellations:
        raise cancellations[0]
    return within_budget
