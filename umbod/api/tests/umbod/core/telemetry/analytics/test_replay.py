import asyncio
from datetime import datetime, timezone
from typing import Literal

import pytest

from umbod.core.telemetry.analytics import LogWriteBatch, UnownedLog
from umbod.core.telemetry.analytics.replay import (
    LogArchiveReplay,
    ReplayBatch,
    ReplayNormalizationFailed,
    ReplayProjection,
    ReplaySummary,
    replay_summary,
)
from umbod.core.telemetry.analytics.write_models import LogArchiveSource


class InMemoryReplayArchive:
    def __init__(self, source: LogArchiveSource) -> None:
        self._source = source
        self.record_count = 1

    async def read(self, batch: ReplayBatch) -> LogArchiveSource:
        return self._source

    async def replace(self, batch: ReplayBatch, project: ReplayProjection) -> ReplaySummary:
        projection = project(self._source)
        self.record_count = len(projection.records)
        return replay_summary(batch, projection)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["preview", "apply"])
@pytest.mark.parametrize("failure_point", ["normalization", "validation"])
async def test_projection_failure_is_sanitized_and_leaves_projection(
    operation: Literal["preview", "apply"], failure_point: Literal["normalization", "validation"],
) -> None:
    source = LogArchiveSource(
        raw_payload=b"private-value",
        encoding="protobuf",
        received_at=datetime(2026, 3, 1, tzinfo=timezone.utc),
        owner=UnownedLog(kind="unowned"),
    )
    store = InMemoryReplayArchive(source)

    def invalid_projection(archived: LogArchiveSource) -> LogWriteBatch:
        if failure_point == "normalization":
            raise RuntimeError(archived.raw_payload.decode())
        return LogWriteBatch(records=())

    replay = LogArchiveReplay(store, invalid_projection)
    project = replay.preview if operation == "preview" else replay.apply
    try:
        raise RuntimeError("private surrounding failure")
    except RuntimeError:
        with pytest.raises(ReplayNormalizationFailed, match=r"^Archived log normalization failed$") as failure:
            await project(ReplayBatch(batch_id=1))

    assert failure.value.__cause__ is None
    assert failure.value.__context__ is None
    assert store.record_count == 1


@pytest.mark.asyncio
async def test_replay_preserves_normalizer_cancellation() -> None:
    store = InMemoryReplayArchive(LogArchiveSource(
        raw_payload=b"private-value",
        encoding="protobuf",
        received_at=datetime(2026, 3, 1, tzinfo=timezone.utc),
        owner=UnownedLog(kind="unowned"),
    ))

    def cancel(archived: LogArchiveSource) -> LogWriteBatch:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await LogArchiveReplay(store, cancel).apply(ReplayBatch(batch_id=1))

    assert store.record_count == 1
