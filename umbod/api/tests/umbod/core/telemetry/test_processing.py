import asyncio
from datetime import UTC, datetime

import pytest

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable, UnownedLog
from umbod.core.telemetry.genai import Disposition
from umbod.core.telemetry.processing import Claim, Idle, ProcessingOutcome, Projection, Receipt, ReceiptProcessor

pytestmark = pytest.mark.asyncio


class MemoryStore:
    def __init__(self) -> None:
        self.work: Claim | Idle = Claim(Receipt(
            id=3, signal=TelemetrySignal.LOGS, encoding="json", raw_payload=b"private body",
            owner=UnownedLog(kind="unowned"), received_at=datetime.now(UTC),
        ), "private token", 1)
        self.written: list[Projection] = []
        self.failed: list[int] = []

    async def claim(self) -> Claim | Idle:
        return self.work

    async def complete(self, claim: Claim, projections: tuple[Projection, ...]) -> bool:
        if self.work != claim:
            return False
        self.written.extend(projections)
        self.work = Idle()
        return True

    async def fail(self, claim: Claim) -> bool:
        if self.work != claim:
            return False
        self.failed.append(claim.receipt.id)
        self.work = Idle()
        return True

    async def retry(self, receipt_id: int) -> bool:
        raise AssertionError("Only operators may retry exhausted work")


async def test_records_are_published_as_a_single_unit() -> None:
    store = MemoryStore()
    results = (Projection(0, 0, 0, 0, 0, Disposition.FAILED), Projection(1, 0, 0, 1, 0, Disposition.UNMAPPED))

    async def project(receipt: Receipt) -> tuple[Projection, ...]:
        assert receipt.id == 3
        assert not store.written
        return results

    assert "private" not in repr(store.work)
    processor = ReceiptProcessor(store, project)
    assert await processor.process_one() == ProcessingOutcome.COMPLETED
    assert await processor.process_one() == ProcessingOutcome.IDLE
    assert store.written == list(results)
    assert not store.failed


@pytest.mark.parametrize("superseded", [False, True])
async def test_unreadable_receipt_only_fails_current_claim(superseded: bool) -> None:
    store = MemoryStore()

    async def unreadable(receipt: Receipt) -> tuple[Projection, ...]:
        if superseded:
            store.work = Idle()
        raise ValueError(receipt.raw_payload)

    result = await ReceiptProcessor(store, unreadable).process_one()
    assert result == (ProcessingOutcome.SUPERSEDED if superseded else ProcessingOutcome.FAILED)
    assert store.failed == ([] if superseded else [3])
    assert not store.written


async def test_cancellation_leaves_the_claim_for_lease_recovery() -> None:
    store = MemoryStore()

    async def cancel(receipt: Receipt) -> tuple[Projection, ...]:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await ReceiptProcessor(store, cancel).process_one()
    assert isinstance(store.work, Claim)
    assert not store.failed and not store.written


async def test_storage_outage_does_not_discard_work() -> None:
    class UnavailableStore(MemoryStore):
        async def complete(self, claim: Claim, projections: tuple[Projection, ...]) -> bool:
            raise TelemetryAnalyticsUnavailable("private details")

    async def project(receipt: Receipt) -> tuple[Projection, ...]:
        return (Projection(0, 0, 0, 0, 0, Disposition.NON_ACTIVITY),)

    store = UnavailableStore()
    assert await ReceiptProcessor(store, project).process_one() == ProcessingOutcome.UNAVAILABLE
    assert isinstance(store.work, Claim)
    assert not store.failed and not store.written
