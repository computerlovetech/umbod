import asyncio

import pytest
from pydantic import ValidationError

from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, PublishingSignalFailureHandler
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.signals import Signal
from umbod.core.usage.config import PersonalUsageConfig
from umbod.core.usage.models import UsageRecord
from umbod.mcp.usage.statistics import UsageDropReason, UsageObservations
from umbod.mcp.usage.writer import UsageWriteBehind

from .conftest import FailureCollector, MemoryUsageWriter


@pytest.fixture
def receiver_failures() -> FailureCollector:
    return FailureCollector()


@pytest.fixture
def signal(usage_failures: FailureCollector, receiver_failures: FailureCollector) -> Signal[ApplicationFailure]:
    def failing_receiver(event: ApplicationFailure) -> None:
        raise RuntimeError('SECRET receiver failure')

    failures = Signal[ApplicationFailure](PublishingSignalFailureHandler(receiver_failures))
    failures.connect('failing', failing_receiver)
    failures.connect('notifications', usage_failures.send)
    return failures


def test_usage_drop_survives_a_failing_diagnostic_receiver(
    signal: Signal[ApplicationFailure], usage_failures: FailureCollector, receiver_failures: FailureCollector,
) -> None:
    observations = UsageObservations(signal, lambda: 0.0)

    observations.drop(UsageDropReason.OVERFLOW, 1)

    assert dict(observations.statistics.dropped)[UsageDropReason.OVERFLOW] == 1
    assert [event.kind for event in usage_failures.events] == [ApplicationFailureKind.USAGE_OVERFLOW]
    assert [event.kind for event in receiver_failures.events] == [ApplicationFailureKind.SIGNAL_RECEIVER]
    assert 'SECRET' not in repr(receiver_failures.events)


@pytest.mark.asyncio
async def test_exhaustion_notifies_other_receivers_safely_and_continues_writing(
    signal: Signal[ApplicationFailure], usage_failures: FailureCollector, receiver_failures: FailureCollector,
    usage_settings: PersonalUsageConfig, usage_writer: MemoryUsageWriter, record: UsageRecord,
) -> None:
    class SecretBackendError(PersistenceOperationError):
        pass

    failure = SecretBackendError('SECRET backend message')
    failure.__cause__ = ValueError('SECRET cause')
    usage_writer.failures = [failure]
    usage_settings.batch_size = 1
    usage_settings.max_retries = 0
    usage_settings.write_timeout_seconds = 0.0128
    runtime = UsageWriteBehind(usage_settings, usage_writer, UsageObservations(signal, lambda: 0.0),
                               lambda: 0.0, asyncio.sleep)
    runtime.start()
    runtime.enqueue(record.model_copy(update={'service_name': 'SECRET payload'}))
    runtime.enqueue(record)
    await runtime.stop()

    assert runtime.statistics.persisted == 1
    assert dict(runtime.statistics.dropped)[UsageDropReason.WRITE] == 1
    assert usage_writer.batches[-1].records == (record,)
    assert [event.kind for event in receiver_failures.events] == [ApplicationFailureKind.SIGNAL_RECEIVER]
    event, = usage_failures.events
    assert event.kind is ApplicationFailureKind.USAGE_WRITE
    attributes = dict(event.attributes)
    assert attributes['exception.type'] == 'PersistenceOperationError'
    assert attributes['usage.failure_category'] == 'persistence_operation'
    assert attributes['usage.attempts'] == 1
    assert attributes['usage.timeout_ms'] == 13
    assert 'exception.stacktrace' not in attributes
    for private in ('SECRET', 'SecretBackendError', record.owner_id, str(record.event_id)):
        assert private not in repr(event)
    with pytest.raises(ValidationError, match='frozen'):
        event.attributes = ()


@pytest.mark.asyncio
async def test_write_throttle_counts_all_losses_and_reports_only_current_batch_at_boundary(
    usage_settings: PersonalUsageConfig, usage_writer: MemoryUsageWriter,
    usage_failures: FailureCollector, record: UsageRecord,
) -> None:
    usage_settings.max_retries = 0
    usage_writer.failures = [PersistenceBusyError(), PersistenceOperationError(),
                             PersistenceDecodingError('usage', 'count', ValueError())]
    now = 0.0
    observations = UsageObservations(usage_failures, lambda: now)
    runtime = UsageWriteBehind(usage_settings, usage_writer, observations, lambda: now, asyncio.sleep)
    runtime.start()
    try:
        for now in (0.0, 59.0):
            usage_writer.attempted.clear()
            runtime.enqueue(record)
            runtime.enqueue(record)
            await asyncio.wait_for(usage_writer.attempted.wait(), 1)
        runtime.projection_failed()
        runtime.projection_failed()
        now = 60.0
        runtime.enqueue(record)
    finally:
        await runtime.stop()

    assert dict(runtime.statistics.dropped)[UsageDropReason.WRITE] == 5
    assert runtime.statistics.persisted == 0
    first, projection, last = usage_failures.events
    assert first.kind is last.kind is ApplicationFailureKind.USAGE_WRITE
    assert dict(first.attributes)['usage.failure_category'] == 'persistence_busy'
    assert dict(first.attributes)['usage.batch_size'] == 2
    assert dict(last.attributes)['usage.failure_category'] == 'persistence_decoding'
    assert dict(last.attributes)['usage.batch_size'] == 1
    assert projection.kind is ApplicationFailureKind.USAGE_PROJECTION
    assert dict(projection.attributes) == {
        'event.name': 'application.failure', 'component': 'mcp_usage', 'operation': 'project',
        'reason': 'projection_failed', 'outcome': 'failure',
    }
