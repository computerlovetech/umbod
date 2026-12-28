from datetime import UTC, datetime, timedelta

import pytest

from umbod.core.activity.collection import ArchiveMode, CollectionQuery, CollectionWindow, ReceiptBucket
from umbod.core.activity.service import CollectionService
from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.reporting import OwnerScope


_NOW = datetime(2026, 11, 12, 12, tzinfo=UTC)
_WINDOW = CollectionWindow(start=_NOW - timedelta(days=90), end=_NOW)
_OWNER = OwnerScope(owner_id="alice")


class RecordingReader:
    def __init__(self) -> None:
        self.queries: list[CollectionQuery] = []

    async def read_collection(self, query: CollectionQuery) -> tuple[ReceiptBucket, ...]:
        self.queries.append(query)
        return ()


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "expected"), [
    ("logs_only", {"logs"}),
    ("all_signals", {"logs", "metrics", "traces"}),
])
async def test_unfiltered_collection_reads_only_captured_signals(mode: ArchiveMode, expected: set[str]) -> None:
    reader = RecordingReader()
    await CollectionService(reader, lambda: _NOW).get_collection(_OWNER, _WINDOW, mode, ())

    query, = reader.queries
    assert sorted(signal.value for signal in query.signals) == sorted(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["disabled", "logs_only"])
async def test_uncaptured_metrics_are_unavailable_without_reading(mode: ArchiveMode) -> None:
    reader = RecordingReader()
    report = await CollectionService(reader, lambda: _NOW).get_collection(
        _OWNER, _WINDOW, mode, (TelemetrySignal.METRICS,),
    )

    assert report.archive_mode == mode
    assert report.coverage == "unavailable"
    assert report.receipts == ()
    assert report.oldest_pending_age_seconds is None
    assert reader.queries == []
