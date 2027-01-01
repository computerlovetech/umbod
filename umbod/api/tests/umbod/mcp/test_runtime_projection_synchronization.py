import asyncio
import json
from contextlib import AsyncExitStack
from traceback import extract_tb
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from unittest.mock import DEFAULT, AsyncMock, MagicMock, Mock

import httpx2
import pytest
from pydantic import ValidationError
from fastmcp.server.http import StarletteWithLifespan
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from messaging.in_memory import InMemoryEventCheckpointStoreFactory, InMemoryEventCheckpointStoreMessages
from tests.support.application_failures import CapturingApplicationFailures
from tests.support.administrator_configuration import policy_revisions
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.models import SetCapabilityInvocationPolicy
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, InvocationPolicyMode
from umbod.core.invocation.policy_store import delete_connector_invocation_policies
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import Database, TransactionMode
from umbod.core.tool_exposure import ExposureDefaults
from tests.support.messaging import InMemoryEventStreamFactory
from messaging.models import MessagingEvent, StreamEvent
from messaging.ports import EventCheckpointStore, EventStream
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, NoFailureContext
from umbod.core.signals import SignalPublisher
from umbod.logging import OpenTelemetryJsonFormatter, create_application_failure_signal
from umbod.mcp.connectors.downstream_mcp.runtime import DownstreamDiscoveryRuntime, DownstreamDiscoverySnapshot
from umbod.mcp.messaging import RuntimeProjectionHealth, RuntimeProjectionSynchronizer
from umbod.mcp.messaging.projection import TransientProjectionReadError
from umbod.mcp.public_app import DynamicPublicMcpDispatcher
from umbod.mcp import public_app
from umbod.mcp.messaging import lifecycle
from tests.persistence_runtime import create_inmemory_runtime
from umbod.mcp.usage import McpUsageRuntime
from umbod.mcp.connectors.client_notifications import ToolListChangedClientNotifier


@pytest.fixture
def events() -> EventStream:
    return InMemoryEventStreamFactory('closed').create()


@pytest.fixture
def checkpoints() -> EventCheckpointStore:
    return InMemoryEventCheckpointStoreFactory(InMemoryEventCheckpointStoreMessages()).create()


def _synchronizer(
    events: EventStream,
    checkpoints: EventCheckpointStore,
    reconcile: Callable[[], Awaitable[None]],
    health: RuntimeProjectionHealth,
    application_failures: SignalPublisher[ApplicationFailure] | None = None,
) -> RuntimeProjectionSynchronizer:
    return RuntimeProjectionSynchronizer(
        events, checkpoints, reconcile, health, interval_seconds=1.0, batch_limit=1,
        application_failures=application_failures if application_failures is not None else CapturingApplicationFailures(),
    )


def _projection_failure(failures: CapturingApplicationFailures, phase: str, stage: str, acknowledged: int) -> ApplicationFailure:
    event, = failures.events
    assert event.kind is ApplicationFailureKind.MCP_RUNTIME_PROJECTION
    assert event.correlation == NoFailureContext()
    attributes = dict(event.attributes)
    assert attributes["component"] == "mcp_runtime_projection"
    assert attributes["projection.phase"] == phase
    assert attributes["projection.stage"] == stage
    assert type(attributes["projection.last_applied_sequence"]) is int
    assert attributes["projection.last_applied_sequence"] == acknowledged
    return event


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["connector.publication.changed", "filesystem.discovery_changed"])
async def test_two_live_workers_independently_replay_and_apply_changes(events: EventStream, checkpoints: EventCheckpointStore, event_type: str) -> None:
    await events.append(MessagingEvent(event_type='connector.discovery.changed', subject='connector'))
    first_reconcile = AsyncMock()
    second_reconcile = AsyncMock()
    first_health = RuntimeProjectionHealth()
    second_health = RuntimeProjectionHealth()
    first = _synchronizer(events, checkpoints, first_reconcile, first_health)
    second = _synchronizer(events, checkpoints, second_reconcile, second_health)

    await first.bootstrap()
    await second.bootstrap()
    await events.append(MessagingEvent(event_type=event_type, subject='connector'))
    await first.poll_once()
    await second.poll_once()

    assert first_health.last_applied_sequence == second_health.last_applied_sequence == 2
    assert first_reconcile.await_count == second_reconcile.await_count == 2


@pytest.mark.asyncio
async def test_bootstrap_fences_many_historical_pages_before_one_hydration_and_replays_loading_mutation(events: EventStream, checkpoints: EventCheckpointStore) -> None:
    for _ in range(7):
        await events.append(MessagingEvent(event_type='connector.discovery.changed', subject='connector'))
    health = RuntimeProjectionHealth()
    calls: list[int] = []

    async def reconcile() -> None:
        assert not health.ready
        calls.append(len(calls))
        if len(calls) == 1:
            await events.append(MessagingEvent(event_type='connector.discovery.changed', subject='connector'))

    failures = CapturingApplicationFailures()
    synchronizer = RuntimeProjectionSynchronizer(
        events, checkpoints, reconcile, health, interval_seconds=1.0, batch_limit=2,
        application_failures=failures,
    )
    await synchronizer.bootstrap()
    assert calls == [0, 1]
    assert health.last_applied_sequence == 8
    assert health.ready
    assert not failures.events


@pytest.mark.asyncio
async def test_event_committed_during_initial_loading_is_replayed(events: EventStream, checkpoints: EventCheckpointStore) -> None:
    reconciliations: list[int] = []

    async def reconcile() -> None:
        reconciliations.append(len(reconciliations))
        if len(reconciliations) == 1:
            await events.append(MessagingEvent(event_type='connector.discovery.changed', subject='connector'))

    health = RuntimeProjectionHealth()
    synchronizer = _synchronizer(events, checkpoints, reconcile, health)
    await synchronizer.bootstrap()

    assert len(reconciliations) == 2
    assert health.last_applied_sequence == 1
    assert health.ready


@pytest.mark.asyncio
async def test_health_remains_closed_until_bootstrap_event_replay_finishes(checkpoints: EventCheckpointStore) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def read(_sequence: int, _limit: int) -> list[StreamEvent]:
        entered.set()
        await release.wait()
        return []

    events = Mock(spec=EventStream)
    events.list_after.side_effect = read
    health = RuntimeProjectionHealth()
    synchronizer = _synchronizer(events, checkpoints, AsyncMock(), health)
    task = asyncio.create_task(synchronizer.bootstrap())
    await entered.wait()
    assert not health.ready
    release.set()
    await task
    assert health.ready


@pytest.mark.asyncio
@pytest.mark.parametrize('initial_operation', ['bootstrap', 'poll_once'])
async def test_bootstrap_and_polling_serialize_projection_and_checkpoint_publication(events: EventStream, checkpoints: EventCheckpointStore, initial_operation: str) -> None:
    await events.append(MessagingEvent(event_type='connector.discovery.changed', subject='connector'))
    entered = asyncio.Event()
    release = asyncio.Event()
    second_started = asyncio.Event()
    calls: list[int] = []

    async def reconcile() -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            entered.set()
            await release.wait()

    health = RuntimeProjectionHealth()
    synchronizer = _synchronizer(events, checkpoints, reconcile, health)
    first = asyncio.create_task(getattr(synchronizer, initial_operation)())
    await entered.wait()

    async def poll() -> None:
        second_started.set()
        await synchronizer.poll_once()

    second = asyncio.create_task(poll())
    await second_started.wait()
    assert calls == [0]
    release.set()
    await asyncio.gather(first, second)
    assert health.last_applied_sequence == 1
    assert health.ready


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["checkpoint_read", "event_read", "reconcile", "checkpoint_write"])
async def test_failed_poll_reports_once_and_retries_from_acknowledged_checkpoint(
    events: EventStream, checkpoints: EventCheckpointStore, stage: str,
) -> None:
    await events.append(MessagingEvent(event_type="connector.discovery.changed", subject="connector"))
    health = RuntimeProjectionHealth()
    failures = CapturingApplicationFailures()
    reader = Mock(spec=EventStream, wraps=events)
    store = Mock(spec=EventCheckpointStore, wraps=checkpoints)
    reconcile = AsyncMock()
    synchronizer = _synchronizer(reader, store, reconcile, health, failures)
    await synchronizer.bootstrap()
    await events.append(MessagingEvent(event_type="connector.discovery.changed", subject="connector"))
    store.reset_mock()
    operation = {
        "checkpoint_read": store.get_last_processed_sequence,
        "event_read": reader.list_after,
        "reconcile": reconcile,
        "checkpoint_write": store.save_last_processed_sequence,
    }[stage]
    error = TimeoutError("projection adapter timed out")
    operation.side_effect = error

    with pytest.raises(TimeoutError) as raised:
        await synchronizer.poll_once()

    assert raised.value is error
    event = _projection_failure(failures, "poll", stage, 1)
    assert dict(event.attributes)["exception.type"] == "TimeoutError"
    assert not health.ready and health.failed
    assert health.last_applied_sequence == 1
    assert [call.args[1] for call in store.save_last_processed_sequence.await_args_list] == (
        [2] if stage == "checkpoint_write" else []
    )

    operation.side_effect = None
    assert await synchronizer.poll_once()
    assert health.ready and not health.failed
    assert health.last_applied_sequence == 2
    assert failures.events == [event]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stage", "invocation", "acknowledged", "writes"),
    [
        pytest.param("checkpoint_read", 1, 0, [], id="initial-checkpoint"),
        pytest.param("event_read", 2, 0, [], id="later-history-page"),
        pytest.param("reconcile", 1, 0, [], id="initial-hydration"),
        pytest.param("checkpoint_write", 1, 0, [2], id="initial-fence"),
        pytest.param("checkpoint_read", 3, 3, [2, 3], id="catch-up-checkpoint"),
        pytest.param("event_read", 5, 3, [2, 3], id="catch-up-event-read"),
        pytest.param("reconcile", 3, 3, [2, 3], id="catch-up-reconcile"),
        pytest.param("checkpoint_write", 3, 3, [2, 3, 4], id="catch-up-write"),
    ],
)
async def test_failed_bootstrap_reports_its_stage_once_and_preserves_prior_saves(
    events: EventStream, checkpoints: EventCheckpointStore, stage: str, invocation: int,
    acknowledged: int, writes: list[int],
) -> None:
    change = MessagingEvent(event_type="connector.discovery.changed", subject="connector")
    await events.append(change)
    await events.append(change)
    health = RuntimeProjectionHealth()
    failures = CapturingApplicationFailures()
    reader = Mock(spec=EventStream, wraps=events)
    store = Mock(spec=EventCheckpointStore, wraps=checkpoints)

    async def hydrate() -> None:
        assert not health.ready
        if store.save_last_processed_sequence.await_count == 0:
            await events.append(change)
            await events.append(change)

    reconcile = AsyncMock(wraps=hydrate)
    synchronizer = _synchronizer(reader, store, reconcile, health, failures)
    operation = {
        "checkpoint_read": store.get_last_processed_sequence,
        "event_read": reader.list_after,
        "reconcile": reconcile,
        "checkpoint_write": store.save_last_processed_sequence,
    }[stage]
    error = RuntimeError("projection adapter failed")
    operation.side_effect = [DEFAULT] * (invocation - 1) + [error]

    with pytest.raises(RuntimeError) as raised:
        await synchronizer.bootstrap()

    assert raised.value is error
    _projection_failure(failures, "bootstrap", stage, acknowledged)
    assert not health.ready and health.failed
    assert health.last_applied_sequence == acknowledged
    assert [call.args[1] for call in store.save_last_processed_sequence.await_args_list] == writes
    consumer_id = store.get_last_processed_sequence.await_args.args[0]
    assert await checkpoints.get_last_processed_sequence(consumer_id) == acknowledged


@pytest.mark.asyncio
async def test_background_retries_transient_event_reads_from_the_saved_checkpoint(
    events: EventStream, checkpoints: EventCheckpointStore, caplog: pytest.LogCaptureFixture,
) -> None:
    await events.append(MessagingEvent(event_type="connector.discovery.changed", subject="connector"))
    health = RuntimeProjectionHealth()
    failures = CapturingApplicationFailures()
    signal = create_application_failure_signal()
    signal.connect("capture", failures.send)
    store = Mock(spec=EventCheckpointStore, wraps=checkpoints)
    idle = asyncio.Event()
    calls: list[str] = []
    async def read(sequence: int, limit: int) -> list[StreamEvent]:
        calls.append(f"read:{sequence}")
        if len(calls) <= 2:
            raise TransientProjectionReadError("sensitive payload")
        batch = await events.list_after(sequence, limit)
        if not batch:
            idle.set()
        return batch

    async def reconcile() -> None:
        assert not health.ready and health.failed
        calls.append("apply")

    async def checkpoint(consumer: str, sequence: int) -> None:
        assert not health.ready and health.failed
        await checkpoints.save_last_processed_sequence(consumer, sequence)

    store.save_last_processed_sequence.side_effect = checkpoint

    reader = Mock(spec=EventStream)
    reader.list_after.side_effect = read
    synchronizer = RuntimeProjectionSynchronizer(
        reader, store, reconcile, health, interval_seconds=0.001, batch_limit=100,
        application_failures=signal,
    )
    task = asyncio.create_task(synchronizer.run())
    try:
        await asyncio.wait_for(idle.wait(), timeout=1)
    finally:
        synchronizer.stop()
        await asyncio.wait_for(task, timeout=1)

    assert calls == ["read:0", "read:0", "read:0", "apply", "read:1"]
    assert [call.args[1] for call in store.save_last_processed_sequence.await_args_list] == [1]
    assert health.last_applied_sequence == 1
    assert health.ready and not health.failed
    assert len(failures.events) == len(caplog.records) == 2
    assert failures.events[0] == failures.events[1]
    for event, record in zip(failures.events, caplog.records, strict=True):
        assert event.kind is ApplicationFailureKind.MCP_RUNTIME_PROJECTION
        assert dict(event.attributes)["projection.phase"] == "poll"
        assert dict(event.attributes)["projection.stage"] == "event_read"
        assert dict(event.attributes)["projection.last_applied_sequence"] == 0
        assert record.levelname == "ERROR"
        assert record.getMessage() == "MCP runtime projection synchronization failed"
        assert record.exc_info is None
    assert "sensitive payload" not in caplog.text


@pytest.mark.asyncio
async def test_background_projection_surfaces_the_last_failure_after_three_read_attempts(
    checkpoints: EventCheckpointStore,
) -> None:
    failures = CapturingApplicationFailures()
    errors = [TransientProjectionReadError(str(attempt)) for attempt in range(3)]
    reader = Mock(spec=EventStream)
    reader.list_after.side_effect = errors
    reconcile = AsyncMock()
    health = RuntimeProjectionHealth()
    synchronizer = RuntimeProjectionSynchronizer(
        reader, checkpoints, reconcile, health, interval_seconds=0.001, batch_limit=100,
        application_failures=failures,
    )
    async with asyncio.timeout(1):
        with pytest.raises(TransientProjectionReadError) as raised:
            await synchronizer.run()

    assert raised.value is errors[-1]
    assert reader.list_after.await_count == 3
    assert len(failures.events) == 3
    assert not health.ready and health.failed and health.last_applied_sequence == 0
    reconcile.assert_not_awaited()


@pytest.mark.asyncio
async def test_stop_interrupts_the_projection_event_read_retry_delay(checkpoints: EventCheckpointStore) -> None:
    failed = asyncio.Event()

    async def read(sequence: int, limit: int) -> list[StreamEvent]:
        failed.set()
        raise TransientProjectionReadError("event source unavailable")

    reader = Mock(spec=EventStream)
    reader.list_after.side_effect = read
    health = RuntimeProjectionHealth()
    synchronizer = RuntimeProjectionSynchronizer(
        reader, checkpoints, AsyncMock(), health, interval_seconds=60, batch_limit=100,
        application_failures=CapturingApplicationFailures(),
    )
    task = asyncio.create_task(synchronizer.run())
    try:
        await asyncio.wait_for(failed.wait(), timeout=1)
    finally:
        synchronizer.stop()
        await asyncio.wait_for(task, timeout=1)

    reader.list_after.assert_awaited_once()
    assert health.failed and not health.ready


@pytest.mark.asyncio
@pytest.mark.parametrize(("stage", "error_type"), [
    ("event_read", RuntimeError),
    ("reconcile", RuntimeError),
    ("reconcile", TransientProjectionReadError),
])
async def test_background_projection_retries_only_classified_event_read_failures(
    events: EventStream, checkpoints: EventCheckpointStore, stage: str, error_type: type[RuntimeError],
) -> None:
    await events.append(MessagingEvent(event_type="connector.discovery.changed", subject="connector"))
    error = error_type("unexpected projection failure")
    reader = Mock(spec=EventStream, wraps=events)
    reconcile = AsyncMock()
    if stage == "event_read":
        reader.list_after.side_effect = error
    else:
        reconcile.side_effect = error
    health = RuntimeProjectionHealth()
    failures = CapturingApplicationFailures()
    synchronizer = _synchronizer(reader, checkpoints, reconcile, health, failures)
    async with asyncio.timeout(1):
        with pytest.raises(RuntimeError) as raised:
            await synchronizer.run()

    assert raised.value is error
    reader.list_after.assert_awaited_once()
    _projection_failure(failures, "poll", stage, 0)
    assert not health.ready and health.failed


@pytest.mark.asyncio
async def test_background_projection_applies_an_event_after_an_idle_interval(
    events: EventStream, checkpoints: EventCheckpointStore,
) -> None:
    polled_again = asyncio.Event()
    applied = asyncio.Event()
    idle_reads = 0

    async def read(sequence: int, limit: int) -> list[StreamEvent]:
        nonlocal idle_reads
        batch = await events.list_after(sequence, limit)
        if sequence > 0:
            applied.set()
        elif not batch:
            idle_reads += 1
            if idle_reads == 2:
                polled_again.set()
        return batch

    reader = Mock(spec=EventStream)
    reader.list_after.side_effect = read
    health = RuntimeProjectionHealth()
    failures = CapturingApplicationFailures()
    synchronizer = RuntimeProjectionSynchronizer(
        reader, checkpoints, AsyncMock(), health, interval_seconds=0.01, batch_limit=100,
        application_failures=failures,
    )
    task = asyncio.create_task(synchronizer.run())
    try:
        async with asyncio.timeout(1):
            await polled_again.wait()
            await events.append(MessagingEvent(event_type="connector.discovery.changed", subject="connector"))
            await applied.wait()
    finally:
        synchronizer.stop()
        await asyncio.wait_for(task, timeout=1)

    assert health.last_applied_sequence == 1
    assert not failures.events


@pytest.mark.asyncio
async def test_stop_wakes_background_projection_with_no_pending_events(
    events: EventStream, checkpoints: EventCheckpointStore,
) -> None:
    reader = Mock(spec=EventStream, wraps=events)
    idle = asyncio.Event()

    async def read(sequence: int, limit: int) -> list[StreamEvent]:
        idle.set()
        return await events.list_after(sequence, limit)

    reader.list_after.side_effect = read
    failures = CapturingApplicationFailures()
    synchronizer = _synchronizer(reader, checkpoints, AsyncMock(), RuntimeProjectionHealth(), failures)
    task = asyncio.create_task(synchronizer.run())
    try:
        await asyncio.wait_for(idle.wait(), timeout=1)
    finally:
        synchronizer.stop()
        await asyncio.wait_for(task, timeout=0.5)
    reader.list_after.assert_awaited_once()
    assert not failures.events


@pytest.mark.asyncio
async def test_empty_poll_reports_only_failed_recovery_without_saving(
    events: EventStream, checkpoints: EventCheckpointStore,
) -> None:
    health = RuntimeProjectionHealth()
    failures = CapturingApplicationFailures()
    store = Mock(spec=EventCheckpointStore, wraps=checkpoints)
    reconcile = AsyncMock()
    synchronizer = _synchronizer(events, store, reconcile, health, failures)
    await synchronizer.bootstrap()
    store.reset_mock()
    store.get_last_processed_sequence.side_effect = RuntimeError("checkpoint unavailable")
    with pytest.raises(RuntimeError):
        await synchronizer.poll_once()
    failures.events.clear()
    store.get_last_processed_sequence.side_effect = None
    error = RuntimeError("recovery failed")
    reconcile.side_effect = error

    with pytest.raises(RuntimeError) as raised:
        await synchronizer.poll_once()
    assert raised.value is error
    event = _projection_failure(failures, "poll", "reconcile", 0)
    assert health.failed and not health.ready
    reconcile.side_effect = None
    assert not await synchronizer.poll_once()
    assert health.ready and not health.failed
    assert failures.events == [event]
    store.save_last_processed_sequence.assert_not_awaited()


@pytest.mark.asyncio
async def test_nested_projection_failure_is_safe_in_the_event_and_single_error_record(
    events: EventStream, checkpoints: EventCheckpointStore, caplog: pytest.LogCaptureFixture,
) -> None:
    await events.append(MessagingEvent(event_type="connector.discovery.changed", subject="connector"))
    failures = CapturingApplicationFailures()
    signal = create_application_failure_signal()
    signal.connect("capture", failures.send)
    health = RuntimeProjectionHealth()
    error = RuntimeError("private-payload", {"Authorization": "private-token"})

    async def reconcile() -> None:
        private_local = {"endpoint": "https://private.example/mcp"}
        try:
            raise ValueError("private-credential", private_local)
        except ValueError as cause:
            raise error from cause

    store = Mock(spec=EventCheckpointStore, wraps=checkpoints)
    synchronizer = _synchronizer(events, store, reconcile, health, signal)
    with pytest.raises(RuntimeError) as raised:
        await synchronizer.poll_once()

    assert raised.value is error
    assert [frame.name for frame in extract_tb(raised.value.__traceback__)][-1] == "reconcile"
    event = _projection_failure(failures, "poll", "reconcile", 0)
    with pytest.raises(ValidationError, match="frozen"):
        event.kind = ApplicationFailureKind.AUDIT_SINK
    assert type(event.attributes) is tuple
    assert all(type(attribute) is tuple for attribute in event.attributes)
    record, = caplog.records
    assert record.exc_info is None
    formatted = OpenTelemetryJsonFormatter("test").format(record)
    payload = json.loads(formatted)
    assert payload["severity_text"] == "ERROR"
    assert payload["body"] == "MCP runtime projection synchronization failed"
    assert payload["attributes"] == {"logger.name": "umbod.application.failure", **dict(event.attributes)}
    assert "trace_id" not in payload and "span_id" not in payload
    assert payload["attributes"]["exception.type"] == "RuntimeError"
    stacktrace = payload["attributes"]["exception.stacktrace"]
    assert 0 < len(stacktrace) <= 4096
    assert "in reconcile" in stacktrace
    assert "ValueError: [message omitted]" in stacktrace
    assert "RuntimeError: [message omitted]" in stacktrace
    consumer_id = store.get_last_processed_sequence.await_args.args[0]
    for evidence in (event.model_dump_json(), formatted, caplog.text):
        assert "private" not in evidence
        assert "Authorization" not in evidence
        assert consumer_id not in evidence


@pytest.mark.asyncio
async def test_scoped_routing_uses_snapshot_publication_without_persistence() -> None:
    definition = NoAuthConnectorDefinition(connector_id='connector', display_name='Connector', tool_name_prefix='connector', endpoint_url='https://example.test/mcp', public_path='/mcp/proxies/connector')
    snapshot = DownstreamDiscoverySnapshot(personal_contracts={}, definitions=(definition,), published_connector_ids=frozenset({'connector'}), records=(), namespaces={}, published_records=(), available_records=(), catalogs=(), descriptions={})
    runtime = Mock(spec=DownstreamDiscoveryRuntime)
    runtime.capture.return_value = snapshot

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        await JSONResponse({'path': scope['path']})(scope, receive, send)

    health = RuntimeProjectionHealth()
    health.ready = True
    dispatcher = DynamicPublicMcpDispatcher(application, runtime, health)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=dispatcher), base_url='http://test') as client:
        response = await client.get('/mcp/proxies/connector/extra')
        runtime.capture.return_value = DownstreamDiscoverySnapshot(personal_contracts={}, definitions=(definition,), published_connector_ids=frozenset(), records=(), namespaces={}, published_records=(), available_records=(), catalogs=(), descriptions={})
        unpublished = await client.get('/mcp/proxies/connector')

    assert response.json() == {'path': '/mcp/extra'}
    assert unpublished.status_code == 404


@pytest.mark.asyncio
async def test_failed_synchronization_blocks_root_requests() -> None:
    health = RuntimeProjectionHealth()
    application = AsyncMock()
    runtime = Mock(spec=DownstreamDiscoveryRuntime)
    dispatcher = DynamicPublicMcpDispatcher(application, runtime, health)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=dispatcher), base_url='http://test') as client:
        response = await client.get('/mcp')
    assert response.status_code == 503
    application.assert_not_awaited()
    runtime.capture.assert_not_called()


@pytest.mark.asyncio
async def test_restart_rebuilds_and_replays_even_with_prior_worker_checkpoint(events: EventStream, checkpoints: EventCheckpointStore) -> None:
    await events.append(MessagingEvent(event_type='connector.discovery.changed', subject='connector'))
    first_health = RuntimeProjectionHealth()
    await _synchronizer(events, checkpoints, AsyncMock(), first_health).bootstrap()
    restarted_health = RuntimeProjectionHealth()
    restarted_reconcile = AsyncMock()
    await _synchronizer(events, checkpoints, restarted_reconcile, restarted_health).bootstrap()
    assert restarted_reconcile.await_count == 1
    assert restarted_health.last_applied_sequence == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("already_failed", [False, True])
async def test_cancellation_during_apply_preserves_health_without_publishing_or_saving(
    events: EventStream, checkpoints: EventCheckpointStore, already_failed: bool,
) -> None:
    change = MessagingEvent(event_type="connector.discovery.changed", subject="connector")
    await events.append(change)
    health = RuntimeProjectionHealth()
    failures = CapturingApplicationFailures()
    store = Mock(spec=EventCheckpointStore, wraps=checkpoints)
    reconcile = AsyncMock()
    synchronizer = _synchronizer(events, store, reconcile, health, failures)
    await synchronizer.bootstrap()
    await events.append(change)
    if already_failed:
        reconcile.side_effect = RuntimeError("projection adapter failed")
        with pytest.raises(RuntimeError):
            await synchronizer.poll_once()
    events_before = failures.events.copy()
    store.reset_mock()
    entered = asyncio.Event()

    async def blocked_reconciliation() -> None:
        entered.set()
        await asyncio.Future[None]()

    reconcile.side_effect = blocked_reconciliation
    task = asyncio.create_task(synchronizer.poll_once())
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert health.failed is already_failed
    assert health.ready is not already_failed
    assert health.last_applied_sequence == 1
    assert failures.events == events_before
    store.save_last_processed_sequence.assert_not_awaited()

    reconcile.side_effect = None
    assert await synchronizer.poll_once()
    assert health.ready and not health.failed
    assert health.last_applied_sequence == 2
    assert failures.events == events_before


def _sql_context(database: Database) -> SimpleNamespace:
    coordinator = SimpleNamespace(reconcile_downstream_capabilities=AsyncMock(), initialize_downstream_capabilities=AsyncMock(), stop=Mock())
    managed = SimpleNamespace(reconcile=AsyncMock())
    return SimpleNamespace(
        api_base_url=None,
        settings=SimpleNamespace(endpoints=SimpleNamespace(mcp_base_url='http://test'), mcp=SimpleNamespace(messaging_transport='sql', metrics_enabled=False, metrics_port=0)),
        persistence_runtime=SimpleNamespace(database=database, readiness=SimpleNamespace(ensure_ready=AsyncMock()), shutdown=AsyncMock()),
        http_app=StarletteWithLifespan(),
        metrics_recorder=Mock(),
        telemetry=SimpleNamespace(application_failures=CapturingApplicationFailures()),
        group_permission_runtime_state=None,
        mcp=SimpleNamespace(
            capability_list_change_notifier=MagicMock(spec=ToolListChangedClientNotifier),
            usage_runtime=Mock(spec=McpUsageRuntime),
            runtime_projection_health=RuntimeProjectionHealth(),
            downstream_mcp_discovery_runtime=Mock(),
            downstream_mcp_discovery_coordinator=coordinator,
            managed_sdk_provider=managed,
            caller_snapshot_middleware=Mock(),
        ),
    )


@pytest.mark.asyncio
async def test_policy_events_replace_complete_snapshots_on_both_sql_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    database = runtime.database
    descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    mutation = CapabilityMutation(database, descriptions, ExposureDefaults())
    connector = ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id="weather")
    key = ConnectorInvocationPolicyKey(connector.kind, connector.connector_id, "forecast")
    workers: list[RuntimeProjectionSynchronizer] = []

    async def change(mode: InvocationPolicyMode, revision: int) -> None:
        operation = SetCapabilityInvocationPolicy(
            operation="set_capability_invocation_policy", capability_kind="tool",
            capability_key=key.operation_name, mode=mode, expected_revision=revision,
        )
        result = await mutation.apply_and_read(
            connector, (operation,), policy_revisions(connector.kind, connector.connector_id),
            "not_required", publish_tool_events=False,
        )
        assert result == ((key.operation_name, revision + 1),)

    def capture(_stack: AsyncExitStack, worker: RuntimeProjectionSynchronizer) -> None:
        workers.append(worker)

    monkeypatch.setattr(public_app, "start_projection", capture)
    async with AsyncExitStack() as stack:
        stack.push_async_callback(runtime.shutdown)
        await change("ask", 0)
        contexts = (_sql_context(database), _sql_context(database))
        projections = [context.mcp.caller_snapshot_middleware.replace_ask_policies for context in contexts]
        for context, publish in zip(contexts, projections, strict=True):
            app = await public_app.build_starlette_app_with_shared_persistence(context)
            await stack.enter_async_context(app.router.lifespan_context(app))
            publish.assert_called_once_with(frozenset({key}))

        await change("direct", 1)
        health = contexts[0].mcp.runtime_projection_health
        with monkeypatch.context() as outage:
            outage.setattr(public_app, "read_ask_policy_keys", AsyncMock(side_effect=OSError("policy read failed")))
            with pytest.raises(OSError, match="policy read failed"):
                await workers[0].poll_once()
        assert health.failed and not health.ready
        projections[0].assert_called_once_with(frozenset({key}))

        async def reconcile(expected: frozenset[ConnectorInvocationPolicyKey]) -> None:
            for worker, publish in zip(workers, projections, strict=True):
                publish.reset_mock()
                assert await worker.poll_once()
                publish.assert_called_once_with(expected)

        await reconcile(frozenset())
        assert health.ready and not health.failed
        await change("ask", 2)
        await reconcile(frozenset({key}))
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as write:
            await delete_connector_invocation_policies(write, connector.kind, connector.connector_id)
            await append_event_in_session(write, connector_discovery_changed_event(connector.kind, connector.connector_id))
        await reconcile(frozenset())


@pytest.mark.asyncio
async def test_sql_bootstrap_without_api_url_reconciles_both_providers(monkeypatch: pytest.MonkeyPatch, events: EventStream, checkpoints: EventCheckpointStore) -> None:
    context = _sql_context(create_inmemory_runtime().database)

    async def shutdown() -> None:
        context.mcp.usage_runtime.stop.assert_awaited_once()

    context.persistence_runtime.shutdown.side_effect = shutdown
    adapters = SimpleNamespace(create_projection_reader=lambda: events, create_checkpoint_store=lambda: checkpoints)
    monkeypatch.setattr(lifecycle, 'McpMessagingAdapterFactory', lambda *_args: adapters)
    app = await public_app.build_starlette_app(context)
    async with app.router.lifespan_context(app):
        assert context.mcp.runtime_projection_health.ready
        context.mcp.downstream_mcp_discovery_coordinator.reconcile_downstream_capabilities.assert_awaited_once()
        context.mcp.managed_sdk_provider.reconcile.assert_awaited_once()
    context.mcp.usage_runtime.stop.assert_awaited_once()
    context.persistence_runtime.shutdown.assert_awaited_once()
