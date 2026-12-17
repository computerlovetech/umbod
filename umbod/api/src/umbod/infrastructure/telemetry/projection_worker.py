import asyncio
from collections.abc import Awaitable, Callable

from umbod.core.signals import SignalPublisher
from umbod.core.telemetry.processing import ProcessingOutcome, Projection, Receipt, ReceiptProcessor

from .projection import project_receipt


async def project_in_thread(receipt: Receipt) -> tuple[Projection, ...]:
    return await asyncio.to_thread(project_receipt, receipt)


class ProjectionWorker:
    def __init__(
        self, processor: ReceiptProcessor, failures: SignalPublisher[ProcessingOutcome],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._processor = processor
        self._failures = failures
        self._sleep = sleep

    async def run(self) -> None:
        while True:
            outcome = await self._process_safely()
            if outcome == ProcessingOutcome.IDLE:
                await self._sleep(1)
            elif outcome == ProcessingOutcome.UNAVAILABLE:
                self._failures.send(outcome)
                await self._sleep(5)
            elif outcome == ProcessingOutcome.FAILED:
                self._failures.send(outcome)

    async def _process_safely(self) -> ProcessingOutcome:
        try:
            return await self._processor.process_one()
        except Exception:
            return ProcessingOutcome.UNAVAILABLE
