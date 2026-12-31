import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastmcp.server.http import StarletteWithLifespan

from messaging.in_memory import InMemoryEventCheckpointStoreFactory, InMemoryEventCheckpointStoreMessages
from tests.support.application_failures import CapturingApplicationFailures
from tests.support.messaging import InMemoryEventStreamFactory
from umbod.core.network.http import AsyncHttpClient
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.permissions.ports import GroupPermissionReader
from umbod.infrastructure import OutboundHttpClientOptions
from umbod.mcp import public_app
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware
from umbod.mcp.messaging import lifecycle
from tests.persistence_runtime import create_inmemory_runtime
from umbod.mcp.usage import McpUsageRuntime
from umbod.mcp.connectors.client_notifications import ToolListChangedClientNotifier
from umbod.mcp.connectors.downstream_mcp.coordinator import DownstreamDiscoveryCoordinator
from umbod.mcp.connectors.sdk.provider import ManagedSdkProvider
from umbod.mcp.messaging import McpHttpClientDisabled, McpMessagingAdapterFactory, RuntimeProjectionHealth, RuntimeProjectionSynchronizer


def runtime_context(transport: str, api_url: str) -> SimpleNamespace:
    context = SimpleNamespace(
        api_base_url=api_url or None,
        settings=SimpleNamespace(endpoints=SimpleNamespace(mcp_base_url="http://test"), mcp=SimpleNamespace(messaging_transport=transport, metrics_enabled=False, metrics_port=0)),
        persistence_runtime=SimpleNamespace(database=create_inmemory_runtime().database, readiness=SimpleNamespace(ensure_ready=AsyncMock()), shutdown=AsyncMock()),
        http_app=StarletteWithLifespan(),
        metrics_recorder=Mock(),
        telemetry=SimpleNamespace(application_failures=CapturingApplicationFailures()),
        group_permission_runtime_state=InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",)),
        mcp=SimpleNamespace(
            caller_snapshot_middleware=Mock(spec=McpCallerSnapshotMiddleware),
            usage_runtime=Mock(spec=McpUsageRuntime),
            runtime_projection_health=RuntimeProjectionHealth(),
            downstream_mcp_discovery_coordinator=Mock(spec=DownstreamDiscoveryCoordinator),
            downstream_mcp_discovery_runtime=Mock(),
            managed_sdk_provider=Mock(spec=ManagedSdkProvider),
            capability_list_change_notifier=MagicMock(spec=ToolListChangedClientNotifier),
        ),
    )

    async def shutdown() -> None:
        context.mcp.usage_runtime.stop.assert_awaited_once()

    context.persistence_runtime.shutdown.side_effect = shutdown
    return context


@pytest.fixture
def messaging_adapter_factory(monkeypatch: pytest.MonkeyPatch) -> Mock:
    adapters = Mock(spec=McpMessagingAdapterFactory)
    adapters.create_projection_reader.return_value = InMemoryEventStreamFactory("closed").create()
    adapters.create_checkpoint_store.return_value = InMemoryEventCheckpointStoreFactory(InMemoryEventCheckpointStoreMessages()).create()
    adapter_factory = Mock(return_value=adapters)
    monkeypatch.setattr(lifecycle, "McpMessagingAdapterFactory", adapter_factory)
    return adapter_factory


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transport,api_url",
    [
        ("http", "http://data-service"),
        ("sql", "http://data-service"),
        ("http", ""),
    ],
)
async def test_event_transport_does_not_select_runtime_data_readers(monkeypatch: pytest.MonkeyPatch, messaging_adapter_factory: Mock, transport: str, api_url: str) -> None:
    context = runtime_context(transport, api_url)
    effective_transport = transport if api_url else "sql"
    needs_http_client = effective_transport == "http"
    http_client = Mock(spec=AsyncHttpClient)
    create_http_client = Mock(return_value=http_client)
    client_factory = Mock(return_value=SimpleNamespace(create=create_http_client))
    monkeypatch.setattr(lifecycle, "OutboundHttpClientFactory", client_factory)
    running = asyncio.Event()
    shutdown = asyncio.Event()

    async def run_until_cancelled(_synchronizer: RuntimeProjectionSynchronizer) -> None:
        running.set()
        try:
            await asyncio.Future[None]()
        finally:
            shutdown.set()

    async def close_http_client() -> None:
        assert shutdown.is_set()

    if needs_http_client:
        monkeypatch.setattr(RuntimeProjectionSynchronizer, "run", run_until_cancelled)
        http_client.aclose.side_effect = close_http_client
    database_permissions = Mock(spec=GroupPermissionReader)
    database_permissions.list_all_group_permissions.return_value = []
    database_reader_factory = Mock(return_value=database_permissions)
    monkeypatch.setattr(public_app, "GroupPermissionStoreService", database_reader_factory)

    app = await public_app.build_starlette_app(context)
    async with app.router.lifespan_context(app):
        expected_client = http_client if needs_http_client else McpHttpClientDisabled.DISABLED
        messaging_adapter_factory.assert_called_once_with(effective_transport, api_url, context.persistence_runtime.database, expected_client)
        assert context.mcp.runtime_projection_health.ready
        context.mcp.caller_snapshot_middleware.replace_ask_policies.assert_called_once_with(frozenset())
        context.mcp.managed_sdk_provider.reconcile.assert_awaited_once()
        context.mcp.downstream_mcp_discovery_coordinator.reconcile_downstream_capabilities.assert_awaited_once()
        if needs_http_client:
            await asyncio.wait_for(running.wait(), timeout=1)
            create_http_client.assert_called_once_with()
            client_factory.assert_called_once()
            factory_settings = client_factory.call_args.kwargs
            options = factory_settings["options"]
            assert isinstance(options, OutboundHttpClientOptions)
            assert options.use_environment_settings
            assert options.follow_redirects
            assert [factory_settings[f"{phase}_timeout_seconds"] for phase in ("connect", "read", "write", "pool")] == [10.0] * 4
            http_client.aclose.assert_not_awaited()
        else:
            client_factory.assert_not_called()
        database_reader_factory.assert_called_once_with(context.persistence_runtime.database)
        database_permissions.list_all_group_permissions.assert_awaited_once()
    if needs_http_client:
        http_client.aclose.assert_awaited_once()
    else:
        http_client.aclose.assert_not_awaited()
    context.mcp.usage_runtime.stop.assert_awaited_once()
    context.persistence_runtime.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_http_client_closes_when_projection_startup_fails(monkeypatch: pytest.MonkeyPatch, messaging_adapter_factory: Mock) -> None:
    context = runtime_context("http", "http://data-service")
    client = Mock(spec=AsyncHttpClient)
    factory = Mock(return_value=SimpleNamespace(create=Mock(return_value=client)))
    monkeypatch.setattr(lifecycle, "OutboundHttpClientFactory", factory)
    context.mcp.downstream_mcp_discovery_coordinator.reconcile_downstream_capabilities.side_effect = RuntimeError("Projection startup failed")

    app = await public_app.build_starlette_app(context)
    with pytest.raises(RuntimeError, match="Projection startup failed"):
        async with app.router.lifespan_context(app):
            pytest.fail("Startup failure must prevent serving")

    messaging_adapter_factory.assert_called_once()
    client.aclose.assert_awaited_once()
    context.persistence_runtime.shutdown.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("messaging_adapter_factory")
async def test_usage_shutdown_failure_still_closes_owned_persistence(monkeypatch: pytest.MonkeyPatch) -> None:
    context = runtime_context('independent-adapter', '')
    context.group_permission_runtime_state = None
    failure = TimeoutError('Usage shutdown budget exceeded')
    context.mcp.usage_runtime.stop.side_effect = failure
    app = await public_app.build_starlette_app(context)

    with pytest.raises(TimeoutError) as raised:
        async with app.router.lifespan_context(app):
            pass

    assert raised.value is failure
    context.mcp.usage_runtime.stop.assert_awaited_once()
    context.persistence_runtime.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_non_http_event_adapter_does_not_require_an_api_url(monkeypatch: pytest.MonkeyPatch, messaging_adapter_factory: Mock) -> None:
    context = runtime_context("independent-adapter", "")
    context.group_permission_runtime_state = None

    app = await public_app.build_starlette_app(context)
    async with app.router.lifespan_context(app):
        messaging_adapter_factory.assert_called_once_with("independent-adapter", "", context.persistence_runtime.database, McpHttpClientDisabled.DISABLED)
        assert context.mcp.runtime_projection_health.ready
    context.mcp.usage_runtime.stop.assert_awaited_once()
    context.persistence_runtime.shutdown.assert_awaited_once()
