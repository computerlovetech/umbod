import asyncio
import json
from typing import Literal
from uuid import UUID

import pytest

from umbod.core.diagnostics import ApplicationFailureKind, NoFailureContext
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.usage.config import PersonalUsageConfig
from umbod.core.usage.models import BuiltinUsageToolTarget, UsageBatch, UsageRecord, UsageTool
from umbod.core.usage.otel import serialize_usage_otel
from umbod.logging import OpenTelemetryJsonFormatter, create_application_failure_signal
from umbod.mcp.usage import writer as writer_module
from umbod.mcp.usage.statistics import UsageDropReason, UsageObservations
from umbod.mcp.usage.writer import UsageWriteBehind

from .conftest import FailureCollector, MemoryUsageWriter, UsageHarness


@pytest.mark.asyncio
async def test_canonical_tool_metadata_counts_towards_byte_admission(harness: UsageHarness, record: UsageRecord) -> None:
    tool = UsageTool(
        target=BuiltinUsageToolTarget(kind='builtin', registered_name='x' * 8192),
        tool_name='Files', connector_name='Umbod',
    )
    observed = record.model_copy(update={'tool': tool})
    harness.settings.max_record_bytes = len(serialize_usage_otel(observed).encode('utf-8')) + 1
    harness.runtime.start()
    harness.runtime.enqueue(observed)
    await harness.runtime.stop()
    assert harness.runtime.statistics.accepted == 0
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.OVERSIZED] == 1
    assert harness.writer.batches == []


@pytest.mark.asyncio
@pytest.mark.parametrize('representation', ['otel', 'tool'])
async def test_unencodable_usage_projection_is_discarded_with_safe_evidence(
    harness: UsageHarness, record: UsageRecord, representation: Literal['otel', 'tool'],
) -> None:
    unencodable = record.model_copy(update={
        'service_name': 'SECRET\ud800',
    } if representation == 'otel' else {
        'tool': record.tool.model_copy(update={'kind': 'SECRET\ud800'}),
    })
    harness.runtime.start()
    try:
        harness.runtime.enqueue(unencodable)
    finally:
        await harness.runtime.stop()

    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.PROJECTION] == 1
    assert harness.writer.batches == []
    assert 'SECRET' not in repr(harness.failures.events)


@pytest.mark.asyncio
async def test_serializer_defect_is_not_reported_as_a_projection_drop(
    harness: UsageHarness, record: UsageRecord, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_serializer(observed: UsageRecord) -> str:
        raise RuntimeError('serializer defect')

    monkeypatch.setattr(writer_module, 'serialize_usage_otel', broken_serializer)
    harness.runtime.start()
    try:
        with pytest.raises(RuntimeError, match='serializer defect'):
            harness.runtime.enqueue(record)
    finally:
        await harness.runtime.stop()

    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.PROJECTION] == 0
    assert harness.writer.batches == []


@pytest.mark.asyncio
async def test_queue_drops_newest_without_blocking_and_drains_batches(harness: UsageHarness, record: UsageRecord) -> None:
    harness.runtime.start()
    for index in range(6):
        harness.runtime.enqueue(record.model_copy(update={'event_id': UUID(int=index + 1)}))
    snapshot = harness.runtime.statistics
    await harness.runtime.stop()
    persisted = [item.event_id.int for batch in harness.writer.batches for item in batch.records]
    assert persisted == [1, 2, 3, 4]
    assert all(len(batch.records) <= 2 for batch in harness.writer.batches)
    assert snapshot.accepted == 4
    assert snapshot.persisted == 0
    assert harness.runtime.statistics.persisted == 4
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.SHUTDOWN] == 0
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.OVERFLOW] == 2
    assert len(harness.failures.events) == 1


@pytest.mark.asyncio
async def test_retry_keeps_identical_batch_and_uses_bounded_backoff(harness: UsageHarness, record: UsageRecord) -> None:
    harness.writer.failures = [
        PersistenceBusyError('unavailable'),
        PersistenceDecodingError('usage', 'count', ValueError('invalid count')),
        PersistenceBusyError('unavailable'),
    ]
    harness.runtime.start()
    harness.runtime.enqueue(record)
    await harness.runtime.stop()
    assert harness.delays == [0.25, 1.0, 4.0]
    assert len(harness.writer.batches) == 4
    assert all(batch == harness.writer.batches[0] for batch in harness.writer.batches)
    assert harness.runtime.statistics.persisted == 1
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.WRITE] == 0
    assert harness.failures.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize('final_error,category', [
    (PersistenceBusyError('SECRET busy'), 'persistence_busy'),
    (PersistenceDecodingError('usage', 'count', ValueError('SECRET invalid')), 'persistence_decoding'),
    (PersistenceOperationError('SECRET backend failure'), 'persistence_operation'),
])
async def test_exhaustion_logs_only_the_final_failure_and_measured_batch_loss(
    usage_settings: PersonalUsageConfig, usage_failures: FailureCollector, record: UsageRecord,
    final_error: Exception, category: str, caplog: pytest.LogCaptureFixture,
) -> None:
    now = 100.0
    delays: list[float] = []

    class TimedWriter(MemoryUsageWriter):
        async def append_usage(self, batch: UsageBatch) -> None:
            nonlocal now
            now += 0.125
            await super().append_usage(batch)

    async def sleep(delay: float) -> None:
        nonlocal now
        delays.append(delay)
        now += delay

    usage_settings.write_timeout_seconds = 5
    writer = TimedWriter()
    writer.failures = [PersistenceBusyError(), PersistenceOperationError(), PersistenceBusyError(), final_error]
    signal = create_application_failure_signal()
    signal.connect('notifications', usage_failures.send)
    runtime = UsageWriteBehind(usage_settings, writer, UsageObservations(signal, lambda: now), lambda: now, sleep)
    runtime.start()
    runtime.enqueue(record)
    runtime.enqueue(record)
    await runtime.stop()

    assert delays == [0.25, 1.0, 4.0]
    assert writer.batches == [UsageBatch(records=(record, record))] * 4
    assert runtime.statistics.persisted == 0
    assert dict(runtime.statistics.dropped)[UsageDropReason.WRITE] == 2
    event, = usage_failures.events
    assert event.kind is ApplicationFailureKind.USAGE_WRITE
    assert event.correlation == NoFailureContext()
    assert len(event.attributes) == 11
    assert dict(event.attributes) == {
        'event.name': 'application.failure', 'component': 'mcp_usage', 'operation': 'append',
        'reason': 'retries_exhausted', 'outcome': 'failure', 'exception.type': type(final_error).__name__,
        'usage.failure_category': category, 'usage.batch_size': 2, 'usage.attempts': 4,
        'usage.elapsed_ms': 5750, 'usage.timeout_ms': 5000,
    }
    logged, = caplog.records
    payload = json.loads(OpenTelemetryJsonFormatter('test').format(logged))
    assert payload['body'] == 'MCP usage batch dropped'
    assert payload['severity_text'] == 'ERROR'
    assert payload['attributes'] == {**dict(event.attributes), 'logger.name': 'umbod.application.failure'}
    assert 'SECRET' not in repr(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize('defect_type', [RuntimeError, TimeoutError])
async def test_unexpected_append_failure_surfaces_on_shutdown_without_retry(
    harness: UsageHarness, record: UsageRecord, defect_type: type[Exception],
) -> None:
    harness.writer.failures = [defect_type('unexpected append failure')]
    harness.runtime.start()
    harness.runtime.enqueue(record)
    harness.runtime.enqueue(record)
    harness.runtime.enqueue(record)
    async with asyncio.timeout(1):
        while harness.runtime.running:
            await asyncio.sleep(0)
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.SHUTDOWN] == 3
    harness.runtime.start()
    assert not harness.runtime.running
    harness.runtime.enqueue(record)
    assert harness.runtime.statistics.accepted == 3
    with pytest.raises(defect_type, match='unexpected append failure'):
        await harness.runtime.stop()

    assert not harness.runtime.running
    assert harness.delays == []
    assert len(harness.writer.batches) == 1
    assert harness.runtime.statistics.persisted == 0
    dropped = dict(harness.runtime.statistics.dropped)
    assert dropped[UsageDropReason.WRITE] == 0
    assert dropped[UsageDropReason.SHUTDOWN] == 4
    assert [event.kind for event in harness.failures.events] == [ApplicationFailureKind.USAGE_SHUTDOWN]


@pytest.mark.asyncio
async def test_shutdown_cancellation_survives_worker_cleanup_failure(
    usage_settings: PersonalUsageConfig, usage_failures: FailureCollector, record: UsageRecord,
) -> None:
    entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    usage_settings.write_timeout_seconds = 10

    class FailingCleanupWriter(MemoryUsageWriter):
        async def append_usage(self, batch: UsageBatch) -> None:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
                raise RuntimeError('private cleanup failure')

    clock = asyncio.get_running_loop().time
    runtime = UsageWriteBehind(usage_settings, FailingCleanupWriter(), UsageObservations(usage_failures, clock), clock, asyncio.sleep)
    runtime.start()
    runtime.enqueue(record)
    await asyncio.wait_for(entered.wait(), 1)
    stopping = asyncio.create_task(runtime.stop())
    try:
        await asyncio.wait_for(cleaning.wait(), 1)
        stopping.cancel('shutdown cancelled by caller')
        release.set()
        with pytest.raises(asyncio.CancelledError, match='shutdown cancelled by caller') as cancelled:
            await asyncio.wait_for(stopping, 1)
        assert cancelled.value.__notes__ == ['Usage worker cleanup failed during cancellation']
        assert dict(runtime.statistics.dropped)[UsageDropReason.SHUTDOWN] == 1
    finally:
        release.set()
        await asyncio.gather(stopping, return_exceptions=True)


@pytest.mark.asyncio
async def test_shutdown_accounts_for_inflight_and_queued_records(harness: UsageHarness, record: UsageRecord) -> None:
    harness.settings.write_timeout_seconds = 1
    harness.writer.blocked = True
    harness.runtime.start()
    for _ in range(4):
        harness.runtime.enqueue(record)
    await asyncio.wait_for(harness.writer.attempted.wait(), timeout=1)
    await harness.runtime.stop()
    assert not harness.runtime.running
    assert harness.delays == []
    assert [event.kind for event in harness.failures.events] == [ApplicationFailureKind.USAGE_SHUTDOWN]
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.WRITE] == 0
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.SHUTDOWN] == 4
    assert harness.runtime.statistics.persisted == 0
    await harness.runtime.stop()
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.SHUTDOWN] == 4


@pytest.mark.asyncio
async def test_attempt_timeout_retries_and_drops_without_stalling_shutdown(harness: UsageHarness, record: UsageRecord) -> None:
    harness.settings.shutdown_timeout_seconds = 1
    harness.writer.blocked = True
    harness.runtime.start()
    harness.runtime.enqueue(record)
    await harness.runtime.stop()
    assert len(harness.writer.batches) == 4
    assert harness.runtime.statistics.persisted == 0
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.WRITE] == 1
    event, = harness.failures.events
    assert event.kind is ApplicationFailureKind.USAGE_WRITE
    attributes = dict(event.attributes)
    assert attributes['usage.failure_category'] == 'write_timeout'
    assert attributes['exception.type'] == 'TimeoutError'
    assert attributes['usage.attempts'] == 4
    assert attributes['usage.timeout_ms'] == 10


@pytest.mark.asyncio
async def test_oversized_utf8_projection_is_rejected_before_queueing(harness: UsageHarness, record: UsageRecord) -> None:
    harness.settings.max_record_bytes = 256
    harness.runtime.start()
    harness.runtime.enqueue(record)
    await harness.runtime.stop()
    assert harness.runtime.statistics.accepted == 0
    assert dict(harness.runtime.statistics.dropped)[UsageDropReason.OVERSIZED] == 1
    assert harness.writer.batches == []


@pytest.mark.asyncio
async def test_startup_and_shutdown_never_prune_usage(harness: UsageHarness, record: UsageRecord) -> None:
    harness.runtime.start()
    harness.runtime.enqueue(record)
    await harness.runtime.stop()
    assert harness.writer.pruned == []


@pytest.mark.asyncio
async def test_partial_batch_flushes_on_deadline_without_shutdown(harness: UsageHarness, record: UsageRecord) -> None:
    harness.runtime.start()
    try:
        harness.runtime.enqueue(record)
        await asyncio.wait_for(harness.writer.attempted.wait(), timeout=1)
        assert harness.writer.batches[0].records == (record,)
    finally:
        await harness.runtime.stop()


@pytest.mark.asyncio
async def test_worker_never_prunes_after_one_day(
    usage_settings: PersonalUsageConfig, usage_writer: MemoryUsageWriter,
    usage_failures: FailureCollector, record: UsageRecord,
) -> None:
    monotonic = [0.0]
    runtime = UsageWriteBehind(
        usage_settings, usage_writer, UsageObservations(usage_failures, lambda: monotonic[0]),
        lambda: monotonic[0], asyncio.sleep,
    )
    runtime.start()
    try:
        runtime.enqueue(record)
        runtime.enqueue(record)
        await asyncio.wait_for(usage_writer.attempted.wait(), timeout=1)
        monotonic[0] = 86401
        usage_writer.attempted.clear()
        runtime.enqueue(record)
        runtime.enqueue(record)
        await asyncio.wait_for(usage_writer.attempted.wait(), timeout=1)
    finally:
        await runtime.stop()
    assert usage_writer.pruned == []


@pytest.mark.asyncio
async def test_disabled_collection_never_starts(harness: UsageHarness) -> None:
    harness.settings.enabled = False
    harness.runtime.start()
    assert not harness.runtime.running
    await harness.runtime.stop()
    assert harness.writer.pruned == []
