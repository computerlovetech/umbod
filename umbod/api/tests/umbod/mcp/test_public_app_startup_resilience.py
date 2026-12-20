import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from urllib.error import URLError

import httpx2
import pytest
from fastmcp.server.http import StarletteWithLifespan

from messaging.in_memory import InMemoryEventCheckpointStoreFactory, InMemoryEventCheckpointStoreMessages
from messaging.models import StreamEvent
from messaging.ports import EventCheckpointStore
from tests.support.application_failures import CapturingApplicationFailures
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.mcp import public_app
from umbod.mcp.messaging import lifecycle
from tests.persistence_runtime import create_inmemory_runtime
from umbod.mcp.usage import McpUsageRuntime
from umbod.mcp.settings import MCPAppSettings
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from umbod.mcp.connectors.native.tools.infrastructure.client_notifications import ToolListChangedClientNotifier
from umbod.mcp.connectors.downstream_mcp.discovery_scheduling import PeriodicDiscoveryRunner
from umbod.mcp.messaging import McpMessagingAdapterFactory
from umbod.mcp.runtime_options import StoreBackedConnectorRuntimeStateSourceStrategy


def _runtime_context() -> SimpleNamespace:
    return SimpleNamespace(
        api_base_url=None,
        source_strategy=StoreBackedConnectorRuntimeStateSourceStrategy(),
        settings=SimpleNamespace(endpoints=SimpleNamespace(mcp_base_url='http://test'), mcp=SimpleNamespace(messaging_transport='sql', metrics_port=0, metrics_enabled=False)),
        persistence_runtime=SimpleNamespace(database=create_inmemory_runtime().database, readiness=SimpleNamespace(ensure_ready=AsyncMock()), shutdown=AsyncMock()),
        http_app=StarletteWithLifespan(),
        telemetry=create_configured_mcp_telemetry(MCPAppSettings()),
        connector_runtime=SimpleNamespace(connector_tool_mappings=()),
        group_permission_runtime_state=None,
        mcp=SimpleNamespace(
            usage_runtime=Mock(spec=McpUsageRuntime),
            downstream_mcp_discovery_runtime=Mock(),
            downstream_mcp_discovery_coordinator=SimpleNamespace(reconcile_native_capabilities=AsyncMock(), initialize_native_capabilities=AsyncMock(), stop=Mock()),
            capability_list_change_notifier=MagicMock(spec=ToolListChangedClientNotifier),
            connector_tool_registry=SimpleNamespace(reconcile_all=AsyncMock(), replace_exposure=Mock()),
        ),
    )


@pytest.fixture
def context(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    return _runtime_context()


@pytest.fixture
def adapters(monkeypatch: pytest.MonkeyPatch) -> Mock:
    adapters = Mock(spec=McpMessagingAdapterFactory)
    adapters.create_checkpoint_store.return_value = InMemoryEventCheckpointStoreFactory(InMemoryEventCheckpointStoreMessages()).create()
    monkeypatch.setattr(lifecycle, 'McpMessagingAdapterFactory', Mock(return_value=adapters))
    return adapters


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [URLError('source unavailable'), ValueError('invalid projection')])
@pytest.mark.parametrize('owns_persistence', [True, False])
async def test_failed_projection_bootstrap_never_enters_ready_lifespan_and_respects_persistence_ownership(context: SimpleNamespace, adapters: Mock, failure: Exception, owns_persistence: bool) -> None:
    failures = CapturingApplicationFailures()
    context.telemetry.application_failures.connect("capture", failures.send)
    reader = SimpleNamespace(list_after=AsyncMock(side_effect=failure))
    adapters.create_projection_reader.return_value = reader
    factory = public_app.build_starlette_app if owns_persistence else public_app.build_starlette_app_with_shared_persistence
    app = await factory(context)
    initial_tasks = asyncio.all_tasks()
    with pytest.raises(type(failure)) as raised:
        async with app.router.lifespan_context(app):
            pytest.fail('Failed bootstrap must not expose MCP')
    assert raised.value is failure
    event, = failures.events
    assert event.kind is ApplicationFailureKind.MCP_RUNTIME_PROJECTION
    assert dict(event.attributes)["projection.phase"] == "bootstrap"
    assert dict(event.attributes)["projection.stage"] == "event_read"
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        health = await client.get("/system/health")
        request = await client.get("/mcp")
    assert health.status_code == request.status_code == 503
    assert health.json() == {
        "status": "unavailable",
        "runtime_synchronization_failed": True,
        "runtime_last_applied_sequence": 0,
    }
    assert request.json() == {"detail": "Runtime synchronization unavailable"}
    reader.list_after.assert_awaited_once()
    assert asyncio.all_tasks() == initial_tasks
    context.mcp.downstream_mcp_discovery_coordinator.initialize_native_capabilities.assert_not_awaited()
    assert context.persistence_runtime.shutdown.await_count == int(owns_persistence)


@pytest.mark.asyncio
async def test_periodic_discovery_task_exit_logs_once_without_failing_shutdown(
    context: SimpleNamespace, adapters: Mock, caplog: pytest.LogCaptureFixture,
) -> None:
    reported = asyncio.Event()

    def record_exit(event: ApplicationFailure) -> None:
        if event.kind is ApplicationFailureKind.DOWNSTREAM_DISCOVERY_TASK_EXIT:
            reported.set()

    async def fail_listing() -> tuple[str, ...]:
        raise OSError("private storage path")

    context.telemetry.application_failures.connect("observe-discovery-exit", record_exit)
    runner = PeriodicDiscoveryRunner(1, fail_listing, AsyncMock(), context.telemetry.application_failures)
    coordinator = context.mcp.downstream_mcp_discovery_coordinator
    coordinator.run = runner.run
    coordinator.stop = runner.stop
    context.mcp.downstream_mcp_periodic_discovery_enabled = True
    adapters.create_projection_reader.return_value = SimpleNamespace(list_after=AsyncMock(return_value=()))
    app = await public_app.build_starlette_app(context)

    async with app.router.lifespan_context(app):
        await asyncio.wait_for(reported.wait(), timeout=1)

    records = [record for record in caplog.records if record.msg == "Periodic downstream MCP discovery stopped"]
    (record,) = records
    assert record.levelname == "ERROR"
    assert record.structured_attributes["discovery.stage"] == "connector_listing"
    assert "private storage path" not in caplog.text
    context.persistence_runtime.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_projection_receiver_failure_is_isolated_from_other_receivers_and_apps(
    context: SimpleNamespace, adapters: Mock, caplog: pytest.LogCaptureFixture,
) -> None:
    failures = CapturingApplicationFailures()
    other_failures = CapturingApplicationFailures()
    other_context = _runtime_context()
    other_context.telemetry.application_failures.connect("capture", other_failures.send)
    await public_app.build_starlette_app(other_context)
    attempted: list[ApplicationFailure] = []

    def fail_receiver(event: ApplicationFailure) -> None:
        attempted.append(event)
        raise RuntimeError("private receiver payload")

    context.telemetry.application_failures.connect("failing-receiver", fail_receiver)
    context.telemetry.application_failures.connect("capture", failures.send)
    failure = OSError("projection source unavailable")
    adapters.create_projection_reader.return_value = SimpleNamespace(list_after=AsyncMock(side_effect=failure))
    app = await public_app.build_starlette_app(context)

    with pytest.raises(OSError, match=r"^projection source unavailable$") as raised:
        async with app.router.lifespan_context(app):
            pytest.fail("Failed bootstrap must not expose MCP")

    assert raised.value is failure
    event, = failures.events
    assert attempted == [event]
    assert event.kind is ApplicationFailureKind.MCP_RUNTIME_PROJECTION
    assert not other_failures.events
    assert not other_context.mcp.runtime_projection_health.failed
    assert context.mcp.runtime_projection_health.failed
    assert not context.mcp.runtime_projection_health.ready
    assert context.mcp.runtime_projection_health.last_applied_sequence == 0
    assert [record.getMessage() for record in caplog.records] == [
        "MCP runtime projection synchronization failed",
        "Signal receiver failed",
    ]
    assert "private receiver payload" not in caplog.text


@pytest.mark.asyncio
async def test_projection_startup_deadline_preserves_timeout_without_failure_signal(
    context: SimpleNamespace, adapters: Mock,
) -> None:
    failures = CapturingApplicationFailures()
    context.telemetry.application_failures.connect("capture", failures.send)
    checkpoint_store = Mock(spec=EventCheckpointStore, wraps=adapters.create_checkpoint_store.return_value)
    adapters.create_checkpoint_store.return_value = checkpoint_store
    cancelled = asyncio.Event()

    async def read(_sequence: int, _limit: int) -> list[StreamEvent]:
        try:
            await asyncio.Future[None]()
        finally:
            cancelled.set()

    adapters.create_projection_reader.return_value = SimpleNamespace(list_after=read)
    app = await public_app.build_starlette_app_with_projection_bootstrap_timeout(context, timeout_seconds=0.01)
    with pytest.raises(TimeoutError):
        async with app.router.lifespan_context(app):
            pytest.fail("Timed out startup must not expose MCP")

    assert cancelled.is_set()
    assert not failures.events
    assert not context.mcp.runtime_projection_health.ready
    assert not context.mcp.runtime_projection_health.failed
    assert context.mcp.runtime_projection_health.last_applied_sequence == 0
    context.mcp.downstream_mcp_discovery_coordinator.reconcile_native_capabilities.assert_not_awaited()
    checkpoint_store.save_last_processed_sequence.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('flush_fails', [False, True])
async def test_lifespan_reports_projection_failure_and_still_flushes_logs(
    context: SimpleNamespace, adapters: Mock, monkeypatch: pytest.MonkeyPatch, flush_fails: bool,
) -> None:
    failure = OSError("private projection source details")
    logging_failure = RuntimeError("could not flush logs")
    failed = asyncio.Event()
    failures = CapturingApplicationFailures()
    context.telemetry.application_failures.connect("capture", failures.send)

    def flush_after_projection_diagnostic() -> None:
        event, = failures.events
        assert event.kind is ApplicationFailureKind.MCP_RUNTIME_PROJECTION
        assert dict(event.attributes)["projection.phase"] == "poll"
        assert "private projection source details" not in repr(event)
        if flush_fails:
            raise logging_failure

    flush = Mock(side_effect=flush_after_projection_diagnostic)
    monkeypatch.setattr(lifecycle, 'flush_logging', flush)

    async def read(sequence: int, limit: int) -> list[StreamEvent]:
        if context.mcp.runtime_projection_health.ready:
            failed.set()
            raise failure
        return []

    adapters.create_projection_reader.return_value = SimpleNamespace(list_after=read)
    app = await public_app.build_starlette_app(context)

    expected_error = ExceptionGroup if flush_fails else OSError
    with pytest.raises(expected_error) as raised:
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(failed.wait(), timeout=1)

    if isinstance(raised.value, ExceptionGroup):
        assert raised.value.exceptions == (failure, logging_failure)
    else:
        assert raised.value is failure
    flush.assert_called_once()
    context.persistence_runtime.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_lifespan_reports_flush_only_failure_after_stopping_projection(
    context: SimpleNamespace, adapters: Mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    polling = asyncio.Event()
    stopped = asyncio.Event()
    failure = OSError("could not flush logs")

    async def read(sequence: int, limit: int) -> list[StreamEvent]:
        if context.mcp.runtime_projection_health.ready:
            polling.set()
            try:
                await asyncio.Future[None]()
            finally:
                stopped.set()
        return []

    def flush() -> None:
        assert stopped.is_set()
        raise failure

    monkeypatch.setattr(lifecycle, 'flush_logging', flush)
    adapters.create_projection_reader.return_value = SimpleNamespace(list_after=read)
    app = await public_app.build_starlette_app(context)

    with pytest.raises(OSError, match=r"^could not flush logs$") as raised:
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(polling.wait(), timeout=1)

    assert raised.value is failure
    context.mcp.usage_runtime.stop.assert_awaited_once()
    context.persistence_runtime.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_lifespan_preserves_independent_projection_cancellation_when_log_flush_fails(
    context: SimpleNamespace, adapters: Mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelling = asyncio.Event()
    flush = Mock(side_effect=OSError("private log destination"))
    monkeypatch.setattr(lifecycle, 'flush_logging', flush)

    async def read(sequence: int, limit: int) -> list[StreamEvent]:
        if context.mcp.runtime_projection_health.ready:
            cancelling.set()
            raise asyncio.CancelledError("projection cancelled independently")
        return []

    adapters.create_projection_reader.return_value = SimpleNamespace(list_after=read)
    app = await public_app.build_starlette_app(context)

    async def serve() -> None:
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(cancelling.wait(), timeout=1)

    lifespan_task = asyncio.create_task(serve())
    with pytest.raises(asyncio.CancelledError, match="projection cancelled independently") as raised:
        await asyncio.wait_for(lifespan_task, timeout=1)

    assert lifespan_task.cancelled()
    assert raised.value.__notes__ == ["Log flushing failed during projection shutdown."]
    assert raised.value.__context__ is None
    flush.assert_called_once()
    context.mcp.usage_runtime.stop.assert_awaited_once()
    context.persistence_runtime.shutdown.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(('cancel_during_cleanup', 'flush_fails'), [(True, False), (False, True), (True, True)])
async def test_lifespan_cancellation_waits_for_projection_cleanup_even_if_flush_fails(
    context: SimpleNamespace, adapters: Mock, monkeypatch: pytest.MonkeyPatch, cancel_during_cleanup: bool, flush_fails: bool,
) -> None:
    polling = asyncio.Event()
    cleaning_up = asyncio.Event()
    finish_cleanup = asyncio.Event()
    flush = Mock(side_effect=OSError("private log destination") if flush_fails else None)
    monkeypatch.setattr(lifecycle, 'flush_logging', flush)

    async def read(sequence: int, limit: int) -> list[StreamEvent]:
        if context.mcp.runtime_projection_health.ready:
            polling.set()
            try:
                await asyncio.Future[None]()
            finally:
                cleaning_up.set()
                await finish_cleanup.wait()
        return []

    adapters.create_projection_reader.return_value = SimpleNamespace(list_after=read)
    app = await public_app.build_starlette_app(context)

    async def serve() -> None:
        async with app.router.lifespan_context(app):
            await polling.wait()
            if not cancel_during_cleanup:
                await asyncio.Future[None]()

    lifespan_task = asyncio.create_task(serve())
    try:
        if not cancel_during_cleanup:
            await asyncio.wait_for(polling.wait(), timeout=1)
            lifespan_task.cancel("lifespan cancelled")
        await asyncio.wait_for(cleaning_up.wait(), timeout=1)
        if cancel_during_cleanup:
            lifespan_task.cancel("lifespan cancelled")
        await asyncio.sleep(0)
        flush.assert_not_called()
        context.persistence_runtime.shutdown.assert_not_awaited()
    finally:
        finish_cleanup.set()
        with pytest.raises(asyncio.CancelledError, match="lifespan cancelled") as raised:
            await asyncio.wait_for(lifespan_task, timeout=1)

    assert lifespan_task.cancelled()
    expected_notes = ["Projection shutdown or log flushing did not complete during lifespan exit."] if flush_fails else []
    assert getattr(raised.value, "__notes__", []) == expected_notes
    assert raised.value.__context__ is None
    flush.assert_called_once()
    context.persistence_runtime.shutdown.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('owns_persistence', [True, False])
async def test_lifespan_cancels_its_projection_consumer_and_respects_persistence_ownership(context: SimpleNamespace, adapters: Mock, owns_persistence: bool) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def read(sequence: int, limit: int) -> list[StreamEvent]:
        if context.mcp.runtime_projection_health.ready:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        return []

    async def shutdown() -> None:
        assert cancelled.is_set()
        context.mcp.usage_runtime.stop.assert_awaited_once()

    reader = SimpleNamespace(list_after=AsyncMock(side_effect=read))
    adapters.create_projection_reader.return_value = reader
    context.persistence_runtime.shutdown.side_effect = shutdown
    factory = public_app.build_starlette_app if owns_persistence else public_app.build_starlette_app_with_shared_persistence
    app = await factory(context)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(started.wait(), timeout=1)
        assert context.mcp.runtime_projection_health.ready
        context.persistence_runtime.shutdown.assert_not_awaited()
    assert cancelled.is_set()
    context.mcp.downstream_mcp_discovery_coordinator.reconcile_native_capabilities.assert_awaited_once()
    assert context.persistence_runtime.shutdown.await_count == int(owns_persistence)
