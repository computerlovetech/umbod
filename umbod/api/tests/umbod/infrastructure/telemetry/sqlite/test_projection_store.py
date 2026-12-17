import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics import ArchivedSignalBatch, OwnedLog, TelemetryAnalyticsUnavailable
from umbod.core.telemetry.genai import Activity, Disposition, Evidence, Harness, Span, map_span
from umbod.core.telemetry.processing import Claim, Idle, Projection
from umbod.infrastructure.telemetry.sqlite.database import SqliteAnalyticsRuntime
from umbod.infrastructure.telemetry.sqlite.projection_schema import validate_projection_schema
from umbod.infrastructure.telemetry.sqlite.projection_store import SqliteProjectionStore
from umbod.infrastructure.telemetry.sqlite.retention import expire_raw_archives
from umbod.infrastructure.telemetry.retention_logging import create_archive_retention_signal

pytestmark = pytest.mark.asyncio


@dataclass
class Clock:
    now: datetime

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 3, 1, tzinfo=timezone.utc))


@asynccontextmanager
async def _open(path: Path, clock: Clock) -> AsyncIterator[SqliteAnalyticsRuntime]:
    runtime = SqliteAnalyticsRuntime.with_retention(
        path, (), raw_archive_retention_days=1, clock=clock,
        retention_events=create_archive_retention_signal(),
    )
    try:
        await runtime.ensure_ready()
        yield runtime
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture
async def runtime(tmp_path: Path, clock: Clock) -> AsyncIterator[SqliteAnalyticsRuntime]:
    async with _open(tmp_path / "projection.sqlite3", clock) as runtime:
        yield runtime


@pytest_asyncio.fixture
async def store(runtime: SqliteAnalyticsRuntime, clock: Clock) -> SqliteProjectionStore:
    await _append(runtime, clock, "first")
    return SqliteProjectionStore(runtime, clock)


async def _append(runtime: SqliteAnalyticsRuntime, clock: Clock, owner: str) -> None:
    await runtime.create_writer().append_signal(ArchivedSignalBatch(
        signal=TelemetrySignal.TRACES, encoding="json", raw_payload=b'{"private":"secret"}',
        owner=OwnedLog(kind="owned", owner_id=owner), received_at=clock.now,
    ))


def _projection(claim: Claim) -> Projection:
    owner = claim.receipt.owner
    assert isinstance(owner, OwnedLog)
    evidence = Evidence(
        owner=owner.owner_id, instance="host", harness=Harness("test", "Test", "", ""),
        receipt_id=str(claim.receipt.id), position=0, receipt_ns=123,
        resource_schema_url="", scope_schema_url="",
    )
    span = Span("a" * 32, "b" * 16, "", 100, 110, "ok", {"gen_ai.operation.name": "chat"})
    activity = map_span(evidence, span, {})
    assert isinstance(activity, Activity)
    return Projection(0, 1, 2, 3, 4, activity)


async def test_schema_rejects_replaced_queue_index(runtime: SqliteAnalyticsRuntime) -> None:
    async with runtime.connection() as connection:
        await connection.execute("DROP INDEX analytics_projection_queue")
        await connection.execute("CREATE INDEX analytics_projection_queue ON analytics_raw_batches(id)")
        with pytest.raises(ValueError, match="Invalid analytics projection schema"):
            await validate_projection_schema(connection)


async def test_expiry_during_writes_rolls_back_derived_rows(
    runtime: SqliteAnalyticsRuntime, store: SqliteProjectionStore, clock: Clock,
) -> None:
    claim = await store.claim()
    assert isinstance(claim, Claim)
    times = iter((clock.now, clock.now + timedelta(seconds=60)))
    completing = SqliteProjectionStore(runtime, times.__next__)
    assert not await completing.complete(claim, (_projection(claim),))
    async with runtime.connection() as connection:
        assert not await connection.execute_fetchall("SELECT * FROM analytics_activity_facts")
        assert not await connection.execute_fetchall("SELECT * FROM analytics_projection_evidence")


async def test_competing_runtimes_fence_stale_completion_and_failure(
    tmp_path: Path, clock: Clock, store: SqliteProjectionStore,
) -> None:
    async with _open(tmp_path / "projection.sqlite3", clock) as runtime:
        competitor = SqliteProjectionStore(runtime, clock)
        results = await asyncio.gather(store.claim(), competitor.claim())
        assert results.count(Idle()) == 1
        original, = (result for result in results if isinstance(result, Claim))
        clock.now += timedelta(seconds=60)
        assert not await store.complete(original, ())
        replacement = await competitor.claim()
        assert isinstance(replacement, Claim)
        assert replacement.token != original.token
        assert replacement.attempt == 2
        assert not await store.complete(original, (_projection(original),))
        assert not await store.fail(original)
        assert await competitor.complete(replacement, (_projection(replacement),))
        assert not await competitor.complete(replacement, ())
        assert await store.claim() == Idle()


@pytest.mark.parametrize("abandoned", [False, True])
async def test_attempt_budget_requires_manual_retry(
    clock: Clock, store: SqliteProjectionStore, abandoned: bool,
) -> None:
    for attempt in range(1, 6):
        claim = await store.claim()
        assert isinstance(claim, Claim)
        assert claim.attempt == attempt
        assert not await store.retry(claim.receipt.id)
        if not abandoned:
            assert await store.fail(claim)
        delay = 60 if abandoned else 2**attempt
        clock.now += timedelta(seconds=delay, microseconds=-1)
        assert await store.claim() == Idle()
        clock.now += timedelta(microseconds=1)
    assert await store.claim() == Idle()
    assert await store.retry(claim.receipt.id)
    assert not await store.retry(claim.receipt.id)
    reset = await store.claim()
    assert isinstance(reset, Claim)
    assert reset.attempt == 1
    assert reset.token != claim.token


async def test_digest_mismatch_fails_without_blocking_legacy_receipt(
    runtime: SqliteAnalyticsRuntime, store: SqliteProjectionStore, clock: Clock,
) -> None:
    await _append(runtime, clock, "second")
    async with runtime.connection() as connection:
        await connection.execute(
            "UPDATE analytics_raw_batches SET payload_sha256 = CASE WHEN id = 1 THEN 'wrong' ELSE NULL END"
        )
        await connection.commit()
    claim = await store.claim()
    assert isinstance(claim, Claim)
    assert claim.receipt.id == 2
    assert await store.retry(1)
    assert await store.claim() == Idle()
    clock.now += timedelta(days=1)
    assert not await store.retry(1)


async def test_expired_raw_is_ineligible_even_before_sweep(
    runtime: SqliteAnalyticsRuntime, store: SqliteProjectionStore, clock: Clock,
) -> None:
    await _append(runtime, clock, "second")
    clock.now += timedelta(days=1, seconds=-1)
    claim = await store.claim()
    assert isinstance(claim, Claim)
    clock.now += timedelta(seconds=1)
    assert not await store.complete(claim, (_projection(claim),))
    assert not await store.fail(claim)
    assert await store.claim() == Idle()
    async with runtime.connection() as connection:
        await expire_raw_archives(connection, runtime.archive_cutoff_us())
        assert not await connection.execute_fetchall("SELECT * FROM analytics_projection_leases")
        assert not await connection.execute_fetchall("SELECT * FROM analytics_activity_facts")


async def test_scoped_facts_deduplicate_and_all_evidence_survives_raw_expiry(
    runtime: SqliteAnalyticsRuntime, store: SqliteProjectionStore, clock: Clock,
) -> None:
    await _append(runtime, clock, "first")
    await _append(runtime, clock, "second")
    for _ in range(3):
        claim = await store.claim()
        assert isinstance(claim, Claim)
        unmapped = Projection(1, 1, 2, 5, 0, Disposition.UNMAPPED)
        assert await store.complete(claim, (_projection(claim), unmapped))
    clock.now += timedelta(days=1)
    async with runtime.connection() as connection:
        await expire_raw_archives(connection, runtime.archive_cutoff_us())
        assert not await connection.execute_fetchall("SELECT * FROM analytics_raw_batches")
        facts = await connection.execute_fetchall("SELECT * FROM analytics_activity_facts")
        links = await connection.execute_fetchall(
            "SELECT * FROM analytics_projection_evidence ORDER BY receipt_id, position"
        )
    assert len(facts) == 2
    assert len(links) == 6
    assert links[0]["activity_id"] == links[2]["activity_id"] != links[4]["activity_id"]
    assert [row["disposition"] for row in links[1::2]] == ["unmapped"] * 3
    assert [row["point_index"] for row in links[::2]] == [4] * 3
    assert all("secret" not in str(tuple(row)) for row in [*facts, *links])


@pytest.mark.parametrize("change", [{"owner": "other"}, {"receipt_id": "other"}, {"position": 1}])
async def test_mismatched_activity_provenance_rejected_before_writing(
    store: SqliteProjectionStore, change: dict[str, str | int],
) -> None:
    claim = await store.claim()
    assert isinstance(claim, Claim)
    item = _projection(claim)
    assert isinstance(item.result, Activity)
    mismatched = replace(item.result, evidence=replace(item.result.evidence, **change))
    with pytest.raises(TelemetryAnalyticsUnavailable):
        await store.complete(claim, (replace(item, result=mismatched),))
    assert await store.complete(claim, (item,))


async def test_duplicate_position_rolls_back_facts_evidence_and_completion(
    runtime: SqliteAnalyticsRuntime, store: SqliteProjectionStore,
) -> None:
    claim = await store.claim()
    assert isinstance(claim, Claim)
    item = _projection(claim)
    with pytest.raises(TelemetryAnalyticsUnavailable):
        await store.complete(claim, (item, item))
    async with runtime.connection() as connection:
        assert not await connection.execute_fetchall("SELECT * FROM analytics_activity_facts")
        assert not await connection.execute_fetchall("SELECT * FROM analytics_projection_evidence")
    assert await store.complete(claim, (item,))
