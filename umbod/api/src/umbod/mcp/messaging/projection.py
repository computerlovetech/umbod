import asyncio
import secrets
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Protocol

from messaging.models import StreamEvent
from messaging.ports import EventCheckpointStore

from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, report_application_failure
from umbod.core.diagnostics.models import RuntimeProjectionFailureContext, RuntimeProjectionPhase, RuntimeProjectionStage
from umbod.core.signals import SignalPublisher


_MAX_EVENT_READ_ATTEMPTS = 3


class TransientProjectionReadError(RuntimeError):
    pass


class ProjectionEventReader(Protocol):
    async def list_after(self, sequence: int, limit: int) -> list[StreamEvent]: ...


class RuntimeProjectionHealth:
    def __init__(self) -> None:
        self.ready = False
        self.last_applied_sequence = 0
        self.failed = False


class RuntimeProjectionSynchronizer:
    def __init__(
        self,
        reader: ProjectionEventReader,
        checkpoints: EventCheckpointStore,
        reconcile: Callable[[], Awaitable[None]],
        health: RuntimeProjectionHealth,
        interval_seconds: float,
        batch_limit: int,
        *,
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        self._reader = reader
        self._checkpoints = checkpoints
        self._reconcile = reconcile
        self._health = health
        self._interval_seconds = interval_seconds
        self._batch_limit = batch_limit
        self._application_failures = application_failures
        self._consumer_id = f'mcp-runtime-{secrets.token_hex(16)}'
        self._stopped = False
        self._poll_wakeup = asyncio.Event()
        self._reconciliation = asyncio.Lock()

    async def bootstrap(self) -> None:
        async with self._reconciliation:
            self._health.ready = False
            phase = RuntimeProjectionPhase.BOOTSTRAP
            sequence = await self._read_checkpoint(phase)
            with self._observe_stage(phase, RuntimeProjectionStage.EVENT_READ):
                events = await self._reader.list_after(sequence, self._batch_limit)
                while events:
                    sequence = events[-1].sequence
                    events = await self._reader.list_after(sequence, self._batch_limit)
            await self._apply(phase)
            await self._write_checkpoint(phase, sequence)
            self._mark_applied(phase)
            while await self._poll_once_or_raise(phase):
                pass
            self._health.ready = True

    @contextmanager
    def _observe_stage(self, phase: RuntimeProjectionPhase, stage: RuntimeProjectionStage) -> Iterator[None]:
        try:
            yield
        except Exception as error:
            self._health.ready = False
            self._health.failed = True
            report_application_failure(
                self._application_failures, ApplicationFailureKind.MCP_RUNTIME_PROJECTION, error,
                RuntimeProjectionFailureContext(phase, stage, self._health.last_applied_sequence),
            )
            raise

    async def _read_checkpoint(self, phase: RuntimeProjectionPhase) -> int:
        with self._observe_stage(phase, RuntimeProjectionStage.CHECKPOINT_READ):
            return await self._checkpoints.get_last_processed_sequence(self._consumer_id)

    async def _write_checkpoint(self, phase: RuntimeProjectionPhase, sequence: int) -> None:
        with self._observe_stage(phase, RuntimeProjectionStage.CHECKPOINT_WRITE):
            await self._checkpoints.save_last_processed_sequence(self._consumer_id, sequence)
        self._health.last_applied_sequence = sequence

    async def _apply(self, phase: RuntimeProjectionPhase) -> None:
        with self._observe_stage(phase, RuntimeProjectionStage.RECONCILE):
            await self._reconcile()

    def _mark_applied(self, phase: RuntimeProjectionPhase) -> None:
        self._health.failed = False
        self._health.ready = phase is RuntimeProjectionPhase.POLL

    async def poll_once(self) -> bool:
        async with self._reconciliation:
            return await self._poll_once_or_raise(RuntimeProjectionPhase.POLL)

    async def _poll_once_or_raise(self, phase: RuntimeProjectionPhase) -> bool:
        outcome = await self._poll_once(phase)
        if isinstance(outcome, TransientProjectionReadError):
            raise outcome
        return outcome

    async def _poll_once(self, phase: RuntimeProjectionPhase) -> bool | TransientProjectionReadError:
        sequence = await self._read_checkpoint(phase)
        try:
            with self._observe_stage(phase, RuntimeProjectionStage.EVENT_READ):
                events = await self._reader.list_after(sequence, self._batch_limit)
        except TransientProjectionReadError as error:
            return error
        if not events:
            if self._health.failed:
                await self._apply(phase)
                self._mark_applied(phase)
            return False
        await self._apply(phase)
        with self._observe_stage(phase, RuntimeProjectionStage.EVENT_READ):
            sequence = events[-1].sequence
        await self._write_checkpoint(phase, sequence)
        self._mark_applied(phase)
        return True

    async def run(self) -> None:
        consecutive_read_failures = 0
        while not self._stopped:
            async with self._reconciliation:
                outcome = await self._poll_once(RuntimeProjectionPhase.POLL)
            if isinstance(outcome, TransientProjectionReadError):
                consecutive_read_failures += 1
                if consecutive_read_failures >= _MAX_EVENT_READ_ATTEMPTS:
                    raise outcome
            else:
                consecutive_read_failures = 0
                if outcome:
                    continue
            if not self._stopped:
                await self._wait_for_next_poll()

    async def _wait_for_next_poll(self) -> None:
        self._poll_wakeup.clear()
        timer = asyncio.get_running_loop().call_later(self._interval_seconds, self._poll_wakeup.set)
        try:
            await self._poll_wakeup.wait()
        finally:
            timer.cancel()

    def stop(self) -> None:
        self._stopped = True
        self._poll_wakeup.set()
