from psycopg_pool import PoolTimeout

from tests.umbod.mcp.connectors.downstream_mcp.discovery_operation_support import empty_personal_discovery, personal_policies
from umbod.core.capabilities import UnrestrictedCapabilityPermissionPolicy
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.capabilities.tools.names import PublicToolIdentity
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorUnitOfWorkService, no_downstream_connector_mutation_fault, utc_clock
from umbod.mcp.signals import SignalToolExecutionPipelineFactory
from tests.umbod.mcp.connectors.downstream_mcp.signal_support import invocation_signals
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.core.activation import ActivationStore, CapabilityRef, create_capability_activation_store
from umbod.core.connectors.downstream_mcp.stores import CONNECTOR_CREDENTIAL_TABLE, CONNECTOR_DEFINITION_TABLE, CONNECTOR_HEALTH_TABLE, ConnectorDefinitionStoreService, ConnectorHealthStoreService, EncryptedCredentialStoreService, TOOL_CATALOG_TABLE, ToolCatalogStoreService
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.persistence import Database, PersistenceBusyError
from tests.persistence_runtime import create_inmemory_runtime
import asyncio
from collections import defaultdict, deque
from datetime import UTC, datetime
from typing import Deque
import mcp.types
import pytest
from umbod.core.invocation import PermitAllConnectorInvocationPolicy
from umbod.core.capabilities.descriptions import SystemConnectorCapabilityDescriptionOverrideStore
from umbod.core.activation import ActivationStatus
from umbod.core.connectors.downstream_mcp.models import ConnectorHealthy, ConnectorUnhealthy, DiscoveredPrompt, DiscoveredToolWithoutOutputSchema, DiscoveryFailed, DiscoveryResult, DiscoverySucceeded, NoAuthConnectorDefinition, NoAuthCredentialState, ToolCatalogSnapshot, ToolIdentity
from umbod.core.connectors.downstream_mcp.stores import ConnectorDefinitionList, ConnectorHealthFound, ConnectorIdQuery, ReplaceToolCatalog, SaveConnectorDefinition, SaveCredential, ToolCatalogFound
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools
from umbod.mcp.connectors.native.tools import install_tool_list_changed_notifier
from umbod.core.connectors.downstream_mcp.personal.tools import DisabledPersonalToolRuntime
from umbod.mcp.connectors.downstream_mcp import ConnectorAwareDownstreamMcpToolProvider
from umbod.mcp.connectors.downstream_mcp.capability_notifications import CapabilityListChangeNotifier, NativeCapabilityProjection
from umbod.mcp.connectors.downstream_mcp.coordinator import DownstreamDiscoveryAdapters, DownstreamDiscoveryCoordinator, DownstreamDiscoveryCoordinatorOptions, DownstreamDiscoveryStores, create_downstream_discovery_coordinator
from tests.support import InMemoryMcpMetricsRecorder
from tests.support.application_failures import CapturingApplicationFailures
from fastmcp import Client, FastMCP

from tests.umbod.infrastructure.mcp_client.client_fakes import wrap_proxy_client
from umbod.infrastructure import DownstreamMcpProxyClient
from fastmcp.client.messages import MessageHandler
NOW = datetime(2026, 1, 2, tzinfo=UTC)

class FakeClock:

    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds

class RecordingNotifier:

    def __init__(self) -> None:
        self.notifications = 0
        self.prompt_notifications = 0
        self.resource_notifications = 0

    def notify_tool_list_changed(self) -> bool:
        self.notifications += 1
        return True

    def notify_prompt_list_changed(self) -> bool:
        self.prompt_notifications += 1
        return True

    def notify_resource_list_changed(self) -> bool:
        self.resource_notifications += 1
        return True

class FakeDiscovery:

    def __init__(self) -> None:
        self.results: dict[str, Deque[DiscoveryResult]] = defaultdict(deque)
        self.calls: list[str] = []
        self.active = 0
        self.maximum_active = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.block = False

    async def discover(self, command: DiscoverDownstreamTools) -> DiscoveryResult:
        connector_id = command.definition.connector_id
        self.calls.append(connector_id)
        self.active += 1
        self.maximum_active = max(self.maximum_active, self.active)
        self.started.set()
        try:
            if self.block:
                await self.release.wait()
            if self.results[connector_id]:
                return self.results[connector_id].popleft()
            return _success(connector_id, 'forecast')
        finally:
            self.active -= 1

class RecordingToolListChangedHandler(MessageHandler):

    def __init__(self) -> None:
        self.changed = asyncio.Event()

    async def on_tool_list_changed(self, message: mcp.types.ToolListChangedNotification) -> None:
        self.changed.set()

class InMemoryClientFactory:

    def __init__(self, server: FastMCP) -> None:
        self._server = server

    def create(self, command: DiscoverDownstreamTools) -> DownstreamMcpProxyClient:
        return wrap_proxy_client(Client(self._server))

class CoordinatorFixture:

    def __init__(self, database: Database, activations: ActivationStore, maximum_concurrency: int=2, refresh_interval_seconds: float=10) -> None:
        self.personal_policies = personal_policies(database)
        self.definitions = ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE)
        self.credentials = EncryptedCredentialStoreService(database, CONNECTOR_CREDENTIAL_TABLE, AuthenticatedTextCipher('test-key'))
        self.catalogs = ToolCatalogStoreService(database, TOOL_CATALOG_TABLE)
        self.health = ConnectorHealthStoreService(database, CONNECTOR_HEALTH_TABLE)
        self.activations = activations
        self.publishing = ConnectorPublishingStoreService(database, PUBLICATION_STATE_TABLE)
        self.events = DatabaseEventStream(database)
        self.discovery = FakeDiscovery()
        self.application_failures = CapturingApplicationFailures()
        self.notifier = RecordingNotifier()
        self.clock = FakeClock()
        self.unit_of_work = DownstreamConnectorUnitOfWorkService(database, AuthenticatedTextCipher("test-key"), no_downstream_connector_mutation_fault, utc_clock)
        self.coordinator = self.build_coordinator(self, self.notifier, maximum_concurrency, refresh_interval_seconds)

    def build_coordinator(self, native_capabilities: NativeCapabilityProjection, notifier: CapabilityListChangeNotifier, maximum_concurrency: int, refresh_interval_seconds: float) -> DownstreamDiscoveryCoordinator:
        return create_downstream_discovery_coordinator(DownstreamDiscoveryStores(definitions=self.definitions, catalogs=self.catalogs, activations=self.activations, publishing=self.publishing, unit_of_work=self.unit_of_work), DownstreamDiscoveryAdapters(discovery=self.discovery, notifier=notifier, native_capabilities=native_capabilities, monotonic_clock=self.clock, random_source=lambda : 1.0, identity_source=self, application_failures=self.application_failures), DownstreamDiscoveryCoordinatorOptions(refresh_interval_seconds=refresh_interval_seconds, maximum_concurrency=maximum_concurrency, jitter_ratio=0.25, maximum_backoff_seconds=max(40, refresh_interval_seconds)))

    @classmethod
    async def create(cls, maximum_concurrency: int=2, refresh_interval_seconds: float=10) -> 'CoordinatorFixture':
        database = create_inmemory_runtime().database
        activations = await create_capability_activation_store(database)
        return cls(database, activations, maximum_concurrency, refresh_interval_seconds)

    async def identities(self) -> tuple[PublicToolIdentity, ...]:
        return ()

    async def native_capability_projection(self) -> tuple[tuple[object, ...], tuple[object, ...]]:
        prompts: list[object] = []
        resources: list[object] = []
        for definition in (await self.definitions.list()).definitions:
            if not await self.publishing.is_published(definition.connector_id):
                continue
            result = await self.catalogs.get(ConnectorIdQuery(connector_id=definition.connector_id))
            if not isinstance(result, ToolCatalogFound):
                continue
            prompts.extend((prompt.model_dump(mode='json') for prompt in result.snapshot.prompts))
            resources.extend((resource.model_dump(mode='json') for resource in result.snapshot.resources))
            resources.extend((template.model_dump(mode='json') for template in result.snapshot.resource_templates))
        return (tuple(sorted(prompts, key=repr)), tuple(sorted(resources, key=repr)))

    async def add(self, connector_id: str) -> None:
        await self.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(connector_id=connector_id, display_name=connector_id, endpoint_url=f'https://{connector_id}.example/mcp')))
        await self.credentials.save(SaveCredential(credential=NoAuthCredentialState(connector_id=connector_id)))

    async def expose(self, connector_id: str, operation_name: str) -> None:
        await self.publishing.publish_connector(connector_id)
        await self.activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id=connector_id, capability_kind="tool", capability_key=operation_name), ActivationStatus.ENABLED)

def _tool(connector_id: str, name: str, description: str='description') -> DiscoveredToolWithoutOutputSchema:
    return DiscoveredToolWithoutOutputSchema(identity=ToolIdentity(connector_id=connector_id, downstream_name=name), title=name, description=description, input_schema={'type': 'object'})

def _success(connector_id: str, *names: str) -> DiscoverySucceeded:
    return DiscoverySucceeded(snapshot=ToolCatalogSnapshot(connector_id=connector_id, discovered_at=NOW, tools=tuple((_tool(connector_id, name) for name in names))))

def _failure(connector_id: str) -> DiscoveryFailed:
    return DiscoveryFailed(connector_id=connector_id, attempted_at=NOW, reason='downstream discovery failed')

@pytest.mark.asyncio
async def test_run_refreshes_on_startup_and_periodically_until_stopped() -> None:
    fixture = await CoordinatorFixture.create(refresh_interval_seconds=0.01)
    await fixture.add('weather')
    task = asyncio.create_task(fixture.coordinator.run())
    try:
        await asyncio.wait_for(fixture.discovery.started.wait(), timeout=1)
        fixture.clock.advance(1)
        async with asyncio.timeout(1):
            while len(fixture.discovery.calls) < 2:
                await asyncio.sleep(0.011)
    finally:
        fixture.coordinator.stop()
        await asyncio.wait_for(task, timeout=1)
    assert fixture.discovery.calls[:2] == ['weather', 'weather']
    assert fixture.application_failures.events == []


_DISCOVERY_CANARY = "periodic-discovery-sensitive-canary"
_DISCOVERY_EXCEPTION_TEXT = f"private connector https://localhost/mcp?token={_DISCOVERY_CANARY}"


@pytest.mark.asyncio
@pytest.mark.parametrize("grouped", [False, True], ids=["pool-timeout", "busy-group"])
async def test_periodic_listing_retries_busy_errors_on_ticks_and_reports_first_failure_per_streak(
    monkeypatch: pytest.MonkeyPatch, grouped: bool,
) -> None:
    interval = 0.02
    fixture = await CoordinatorFixture.create(refresh_interval_seconds=interval)
    attempted_at: list[float] = []
    list_definitions = fixture.definitions.list
    send_failure = fixture.application_failures.send

    def fail_after_receiving(event: ApplicationFailure) -> None:
        send_failure(event)
        raise RuntimeError(_DISCOVERY_EXCEPTION_TEXT)

    async def list_with_outages() -> ConnectorDefinitionList:
        attempted_at.append(asyncio.get_running_loop().time())
        match len(attempted_at):
            case 1 | 2 | 4:
                timeout = PoolTimeout(_DISCOVERY_EXCEPTION_TEXT)
                if grouped:
                    raise ExceptionGroup(_DISCOVERY_EXCEPTION_TEXT, [timeout, PersistenceBusyError(_DISCOVERY_EXCEPTION_TEXT)])
                raise timeout
            case 5:
                fixture.coordinator.stop()
        return await list_definitions()

    monkeypatch.setattr(fixture.definitions, "list", list_with_outages)
    monkeypatch.setattr(fixture.application_failures, "send", fail_after_receiving)
    await asyncio.wait_for(fixture.coordinator.run(), timeout=2)

    assert len(attempted_at) == 5
    assert all(later - earlier >= interval * 0.9 for earlier, later in zip(attempted_at, attempted_at[1:], strict=False))
    assert [
        (dict(event.attributes)["discovery.stage"], dict(event.attributes)["discovery.reason"])
        for event in fixture.application_failures.events
    ] == [("connector_listing", "persistence_busy")] * 2
    assert all(_DISCOVERY_CANARY not in event.model_dump_json() for event in fixture.application_failures.events)


@pytest.mark.asyncio
async def test_periodic_sweep_retries_only_after_all_workers_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = await CoordinatorFixture.create(refresh_interval_seconds=0.01)
    for connector_id in ("fails", "settles"):
        await fixture.add(connector_id)
    sibling_started = asyncio.Event()
    cleanup_started = asyncio.Event()
    allow_cleanup = asyncio.Event()
    settled = asyncio.Event()
    retry_started = asyncio.Event()
    discover = fixture.discovery.discover

    async def discover_with_interrupted_sweep(command: DiscoverDownstreamTools) -> DiscoveryResult:
        if settled.is_set():
            retry_started.set()
            fixture.coordinator.stop()
            return await discover(command)
        if command.definition.connector_id == "fails":
            await sibling_started.wait()
            raise PersistenceBusyError(_DISCOVERY_EXCEPTION_TEXT)
        sibling_started.set()
        try:
            await asyncio.Future[None]()
        finally:
            cleanup_started.set()
            await allow_cleanup.wait()
            settled.set()
        return await discover(command)

    monkeypatch.setattr(fixture.discovery, "discover", discover_with_interrupted_sweep)
    task = asyncio.create_task(fixture.coordinator.run())
    try:
        await asyncio.wait_for(cleanup_started.wait(), timeout=1)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(retry_started.wait(), timeout=0.04)
        assert fixture.application_failures.events == []
        allow_cleanup.set()
        await asyncio.wait_for(task, timeout=1)
    finally:
        allow_cleanup.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert retry_started.is_set()
    [event] = fixture.application_failures.events
    assert dict(event.attributes)["discovery.stage"] == "sweep"
    assert dict(event.attributes)["discovery.reason"] == "persistence_busy"


@pytest.mark.asyncio
async def test_periodic_task_reports_unexpected_listing_exit_and_preserves_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await CoordinatorFixture.create()
    original = RuntimeError(_DISCOVERY_EXCEPTION_TEXT)

    async def broken_listing() -> ConnectorDefinitionList:
        raise original

    monkeypatch.setattr(fixture.definitions, "list", broken_listing)
    with pytest.raises(RuntimeError) as raised:
        await asyncio.wait_for(fixture.coordinator.run(), timeout=1)

    assert raised.value is original
    [event] = fixture.application_failures.events
    assert dict(event.attributes)["discovery.stage"] == "connector_listing"
    assert dict(event.attributes)["discovery.reason"] == "unexpected_task_exit"
    assert _DISCOVERY_CANARY not in event.model_dump_json()


@pytest.mark.asyncio
async def test_periodic_task_does_not_retry_a_sweep_with_a_mixed_failure_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add("weather")
    original = ExceptionGroup("worker errors", [
        PersistenceBusyError(_DISCOVERY_EXCEPTION_TEXT), ValueError(_DISCOVERY_EXCEPTION_TEXT),
    ])

    async def broken_discovery(_command: DiscoverDownstreamTools) -> DiscoveryResult:
        raise original

    monkeypatch.setattr(fixture.discovery, "discover", broken_discovery)
    with pytest.raises(ExceptionGroup) as raised:
        await asyncio.wait_for(fixture.coordinator.run(), timeout=1)

    assert raised.value.exceptions == (original,)
    [event] = fixture.application_failures.events
    assert dict(event.attributes)["discovery.stage"] == "sweep"
    assert dict(event.attributes)["discovery.reason"] == "unexpected_task_exit"
    assert _DISCOVERY_CANARY not in event.model_dump_json()


@pytest.mark.asyncio
async def test_periodic_task_cancellation_does_not_report_discovery_failure() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add("weather")
    fixture.discovery.block = True
    task = asyncio.create_task(fixture.coordinator.run())
    try:
        await asyncio.wait_for(fixture.discovery.started.wait(), timeout=1)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert fixture.application_failures.events == []


@pytest.mark.asyncio
async def test_refresh_does_not_overlap_for_same_connector() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add('weather')
    fixture.discovery.block = True
    first = asyncio.create_task(fixture.coordinator.refresh_connector('weather'))
    await fixture.discovery.started.wait()
    await fixture.coordinator.refresh_connector('weather')
    fixture.discovery.release.set()
    await first
    assert fixture.discovery.calls == ['weather']

@pytest.mark.asyncio
async def test_refresh_bounds_discovery_concurrency() -> None:
    fixture = await CoordinatorFixture.create(maximum_concurrency=2)
    for connector_id in ('a', 'b', 'c'):
        await fixture.add(connector_id)
    fixture.discovery.block = True
    task = asyncio.create_task(fixture.coordinator.refresh_configured_connectors(force=True))
    while fixture.discovery.maximum_active < 2:
        await asyncio.sleep(0)
    assert fixture.discovery.maximum_active == 2
    fixture.discovery.release.set()
    await task
    assert fixture.discovery.maximum_active == 2

@pytest.mark.asyncio
async def test_failures_use_exponential_backoff_with_jitter_and_reset_after_success() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add('weather')
    fixture.discovery.results['weather'].extend((
        _failure('weather'), _failure('weather'), _failure('weather'),
        _success('weather', 'forecast'), _failure('weather'),
    ))
    await fixture.coordinator.refresh_configured_connectors(force=True)
    fixture.clock.advance(12.4)
    await fixture.coordinator.refresh_configured_connectors(False)
    assert len(fixture.discovery.calls) == 1
    fixture.clock.advance(0.1)
    await fixture.coordinator.refresh_configured_connectors(False)
    assert len(fixture.discovery.calls) == 2
    fixture.clock.advance(24.9)
    await fixture.coordinator.refresh_configured_connectors(False)
    assert len(fixture.discovery.calls) == 2
    fixture.clock.advance(0.1)
    await fixture.coordinator.refresh_configured_connectors(False)
    fixture.clock.advance(50)
    await fixture.coordinator.refresh_configured_connectors(False)
    fixture.clock.advance(12.5)
    await fixture.coordinator.refresh_configured_connectors(False)
    assert len(fixture.discovery.calls) == 5
    assert [dict(event.attributes)["failure_count"] for event in fixture.application_failures.events] == [1, 2, 3, 1]

@pytest.mark.asyncio
async def test_run_cancels_cleanly_while_discovery_is_active() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add('weather')
    fixture.discovery.block = True
    task = asyncio.create_task(fixture.coordinator.run())
    await fixture.discovery.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fixture.discovery.active == 0

@pytest.mark.asyncio
async def test_success_reconciles_added_changed_removed_catalog_and_activation() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add('weather')
    await fixture.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(connector_id='weather', discovered_at=NOW, tools=(_tool('weather', 'changed', 'old'), _tool('weather', 'removed')))))
    await fixture.expose('weather', 'changed')
    await fixture.expose('weather', 'removed')
    fixture.discovery.results['weather'].append(DiscoverySucceeded(snapshot=ToolCatalogSnapshot(connector_id='weather', discovered_at=NOW, tools=(_tool('weather', 'added'), _tool('weather', 'changed', 'new')))))
    await fixture.coordinator.refresh_connector('weather')
    catalog = await fixture.catalogs.get(ConnectorIdQuery(connector_id='weather'))
    assert isinstance(catalog, ToolCatalogFound)
    assert [tool.identity.downstream_name for tool in catalog.snapshot.tools] == ['added', 'changed']
    assert await fixture.activations.get_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="tool", capability_key='changed')) == ActivationStatus.ENABLED
    assert await fixture.activations.get_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="tool", capability_key='removed')) == ActivationStatus.DISABLED
    assert fixture.notifier.notifications == 1

@pytest.mark.asyncio
async def test_failed_discovery_retains_last_known_good_catalog_and_activation_with_sanitized_health() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add('weather')
    await fixture.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(connector_id='weather', discovered_at=NOW, tools=(_tool('weather', 'forecast'),))))
    await fixture.expose('weather', 'forecast')
    fixture.discovery.results['weather'].append(_failure('weather'))
    await fixture.coordinator.refresh_connector('weather')
    catalog = await fixture.catalogs.get(ConnectorIdQuery(connector_id='weather'))
    health = await fixture.health.get(ConnectorIdQuery(connector_id='weather'))
    assert isinstance(catalog, ToolCatalogFound)
    assert [tool.identity.downstream_name for tool in catalog.snapshot.tools] == ['forecast']
    assert await fixture.activations.get_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="tool", capability_key='forecast')) == ActivationStatus.ENABLED
    assert isinstance(health, ConnectorHealthFound)
    assert isinstance(health.health, ConnectorUnhealthy)
    assert health.health.reason == 'downstream discovery failed'
    assert fixture.notifier.notifications == 0

@pytest.mark.asyncio
async def test_success_records_healthy_status() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add('weather')
    await fixture.coordinator.refresh_connector('weather')
    health = await fixture.health.get(ConnectorIdQuery(connector_id='weather'))
    assert isinstance(health, ConnectorHealthFound)
    assert isinstance(health.health, ConnectorHealthy)

@pytest.mark.asyncio
@pytest.mark.parametrize('published,enabled,expected', [(False, True, 0), (True, False, 0), (True, True, 1)])
async def test_notification_occurs_only_when_effective_exposed_tool_changes(published: bool, enabled: bool, expected: int) -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add('weather')
    await fixture.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(connector_id='weather', discovered_at=NOW, tools=(_tool('weather', 'forecast', 'old'),))))
    if published:
        await fixture.publishing.publish_connector('weather')
    if enabled:
        await fixture.activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="tool", capability_key='forecast'), ActivationStatus.ENABLED)
    fixture.discovery.results['weather'].append(DiscoverySucceeded(snapshot=ToolCatalogSnapshot(connector_id='weather', discovered_at=NOW, tools=(_tool('weather', 'forecast', 'new'),))))
    await fixture.coordinator.refresh_connector('weather')
    assert fixture.notifier.notifications == expected

@pytest.mark.asyncio
async def test_prompt_notification_ignores_discovery_time_but_tracks_listed_metadata() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add('weather')
    await fixture.publishing.publish_connector('weather')
    prompt = DiscoveredPrompt(name='brief', title='Brief', description='old')
    await fixture.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(connector_id='weather', discovered_at=NOW, tools=(), prompts=(prompt,))))
    fixture.discovery.results['weather'].extend((DiscoverySucceeded(snapshot=ToolCatalogSnapshot(connector_id='weather', discovered_at=datetime(2026, 1, 3, tzinfo=UTC), tools=(), prompts=(prompt,))), DiscoverySucceeded(snapshot=ToolCatalogSnapshot(connector_id='weather', discovered_at=datetime(2026, 1, 4, tzinfo=UTC), tools=(), prompts=(prompt.model_copy(update={'description': 'new'}),)))))
    await fixture.coordinator.refresh_connector('weather')
    assert fixture.notifier.prompt_notifications == 0
    await fixture.coordinator.refresh_connector('weather')
    assert fixture.notifier.prompt_notifications == 1
    assert fixture.notifier.resource_notifications == 0

@pytest.mark.asyncio
async def test_catalog_reconciliation_notifies_connected_session_and_updates_exposure() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add('weather')
    await fixture.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(connector_id='weather', discovered_at=NOW, tools=(_tool('weather', 'forecast'),))))
    await fixture.expose('weather', 'forecast')
    downstream = FastMCP('downstream')

    @downstream.tool(name='alerts')
    def alerts() -> str:
        return 'alerts'
    public = FastMCP('public')
    notifier = install_tool_list_changed_notifier(public)
    signals = invocation_signals(InMemoryMcpMetricsRecorder())
    from umbod.mcp.connectors.downstream_mcp.runtime import DownstreamDiscoveryStores as RuntimeDiscoveryStores, create_downstream_discovery_runtime

    discovery_runtime = create_downstream_discovery_runtime(RuntimeDiscoveryStores(personal_policies=fixture.personal_policies, definitions=fixture.definitions, credentials=fixture.credentials, catalogs=fixture.catalogs, publishing=fixture.publishing, activations=fixture.activations, descriptions=SystemConnectorCapabilityDescriptionOverrideStore()), fixture.application_failures)
    await discovery_runtime.reconcile()
    provider = ConnectorAwareDownstreamMcpToolProvider(discovery_runtime=discovery_runtime, personal_discovery=empty_personal_discovery(discovery_runtime), personal_runtime=DisabledPersonalToolRuntime(), definitions=fixture.definitions, credentials=fixture.credentials, catalogs=fixture.catalogs, publishing=fixture.publishing, activations=fixture.activations, client_factory=InMemoryClientFactory(downstream), execution_permissions=UnrestrictedCapabilityPermissionPolicy(), connector_scope='', signals=signals, execution_pipelines=SignalToolExecutionPipelineFactory(signals, PermitAllConnectorInvocationPolicy()), reserved_tool_names=frozenset())
    public.add_provider(provider)
    coordinator = fixture.build_coordinator(provider, notifier, 2, 10)
    fixture.discovery.results['weather'].append(_success('weather', 'alerts'))
    handler = RecordingToolListChangedHandler()
    async with Client(public, message_handler=handler, mode='legacy') as client:
        assert [tool.name for tool in await client.list_tools()] == ['weather_forecast']
        assert notifier.notify_tool_list_changed() is True
        await asyncio.wait_for(handler.changed.wait(), timeout=1)
        handler.changed.clear()
        await fixture.activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="tool", capability_key='alerts'), ActivationStatus.ENABLED)
        await coordinator.refresh_connector('weather')
        await asyncio.wait_for(handler.changed.wait(), timeout=1)
        assert [tool.name for tool in await client.list_tools()] == ['weather_alerts']


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ("edit", "delete"))
async def test_late_success_does_not_overwrite_changed_or_deleted_definition(mutation: str) -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add("weather")
    fixture.discovery.block = True
    task = asyncio.create_task(fixture.coordinator.refresh_connector("weather"))
    await fixture.discovery.started.wait()
    if mutation == "delete":
        await fixture.definitions.delete(ConnectorIdQuery(connector_id="weather"))
    else:
        await fixture.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
            connector_id="weather", display_name="Weather", endpoint_url="https://changed.example/mcp",
        )))
    fixture.discovery.release.set()
    await task
    assert not (await fixture.catalogs.get(ConnectorIdQuery(connector_id="weather"))).found
    assert await fixture.events.list_after(0, 100) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("obsolete_probe_failed", "next_due"), [(False, 12.5), (True, 30)])
async def test_obsolete_success_keeps_due_time_but_obsolete_failure_keeps_backoff(
    obsolete_probe_failed: bool, next_due: float,
) -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add("weather")
    fixture.discovery.results["weather"].append(_failure("weather"))
    await fixture.coordinator.refresh_connector("weather")

    fixture.clock.advance(5)
    fixture.discovery.results["weather"].append(
        _failure("weather") if obsolete_probe_failed else _success("weather", "old"),
    )
    fixture.discovery.started.clear()
    fixture.discovery.block = True
    attempt = asyncio.create_task(fixture.coordinator.refresh_connector("weather"))
    await fixture.discovery.started.wait()
    await fixture.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
        connector_id="weather", display_name="Weather", endpoint_url="https://changed.example/mcp",
    )))
    fixture.discovery.release.set()
    await attempt

    fixture.clock.advance(next_due - 5 - 0.25)
    await fixture.coordinator.refresh_configured_connectors(force=False)
    assert fixture.discovery.calls == ["weather", "weather"]
    fixture.clock.advance(0.25)
    await fixture.coordinator.refresh_configured_connectors(force=False)
    assert fixture.discovery.calls == ["weather", "weather", "weather"]
    counts = [dict(event.attributes)["failure_count"] for event in fixture.application_failures.events]
    assert counts == ([1, 2] if obsolete_probe_failed else [1])


@pytest.mark.asyncio
async def test_successful_background_discovery_publishes_durable_change_event() -> None:
    fixture = await CoordinatorFixture.create()
    await fixture.add("weather")
    await fixture.coordinator.refresh_connector("weather")
    events = await fixture.events.list_after(0, 100)
    assert len(events) == 1
    assert events[0].event.event_type == "connector.discovery.changed"
    assert events[0].event.metadata == {"connector_kind": "downstream_mcp", "connector_id": "weather"}
    assert (await fixture.health.get(ConnectorIdQuery(connector_id="weather"))).found


@pytest.mark.asyncio
async def test_two_workers_ignore_late_success_from_an_older_probe() -> None:
    from datetime import timedelta

    database = create_inmemory_runtime().database
    activations = await create_capability_activation_store(database)
    older = CoordinatorFixture(database, activations)
    newer = CoordinatorFixture(database, activations)
    await older.add("weather")
    older.discovery.block = True
    older.discovery.results["weather"].append(_success("weather", "old"))
    newer_result = _success("weather", "new").model_copy(update={
        "snapshot": _success("weather", "new").snapshot.model_copy(update={"discovered_at": NOW + timedelta(seconds=1)}),
    })
    newer.discovery.results["weather"].append(newer_result)
    old_task = asyncio.create_task(older.coordinator.refresh_connector("weather"))
    await older.discovery.started.wait()
    await newer.coordinator.refresh_connector("weather")
    older.discovery.release.set()
    await old_task
    persisted = await older.catalogs.get(ConnectorIdQuery(connector_id="weather"))
    assert isinstance(persisted, ToolCatalogFound)
    assert persisted.snapshot == newer_result.snapshot
    assert len(await older.events.list_after(0, 100)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("result", (_success("other", "forecast"), _failure("other")))
async def test_manual_refresh_rejects_mismatched_results_without_changing_the_catalog(result: DiscoveryResult) -> None:
    from umbod.core.connectors.downstream_mcp.catalog.lifecycle import DownstreamConnectorCatalogLifecycle
    from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorQueries

    fixture = await CoordinatorFixture.create()
    await fixture.add("weather")
    queries = DownstreamConnectorQueries(fixture.definitions, fixture.credentials, fixture.catalogs, fixture.health, fixture.publishing)
    lifecycle = DownstreamConnectorCatalogLifecycle(fixture.discovery, fixture.unit_of_work, queries, fixture)
    await lifecycle.refresh("weather")
    query = ConnectorIdQuery(connector_id="weather")
    before = await fixture.catalogs.get(query)
    assert isinstance(before, ToolCatalogFound)
    health_before = await fixture.health.get(query)
    events_before = await fixture.events.list_after(0, 100)
    fixture.discovery.results["weather"].append(result)

    with pytest.raises(ValueError, match=r"^Discovery result does not match the admitted connector$"):
        await lifecycle.refresh("weather")

    assert await fixture.catalogs.get(query) == before
    assert await fixture.health.get(query) == health_before
    assert await fixture.events.list_after(0, 100) == events_before


@pytest.mark.asyncio
@pytest.mark.parametrize("entrypoint", ("manual", "background"))
@pytest.mark.parametrize("result_kind", ("success", "failure"))
@pytest.mark.parametrize("concurrent_change", ("reauthorization", "newer_success"))
async def test_probe_admission_rejects_obsolete_credentials_catalog_and_failure(
    entrypoint: str, result_kind: str, concurrent_change: str,
) -> None:
    from umbod.core.connectors.downstream_mcp.catalog.lifecycle import DownstreamConnectorCatalogLifecycle
    from umbod.core.connectors.downstream_mcp.errors import ObsoleteDownstreamCatalogError
    from umbod.core.connectors.downstream_mcp.management import ApplyDiscoveredCatalog, DownstreamConnectorQueries, PreserveActivation, PreservePublication, ReplaceCatalog, ReplaceCredential, ReplaceDownstreamConnectorAggregate, ReplaceHealth
    from umbod.core.connectors.downstream_mcp.models import StaticBearerConnectorDefinition, StaticBearerCredentialState

    fixture = await CoordinatorFixture.create()
    definition = StaticBearerConnectorDefinition(
        connector_id="weather", display_name="Weather", endpoint_url="https://weather.example/mcp",
    )
    await fixture.definitions.save(SaveConnectorDefinition(definition=definition))
    await fixture.credentials.save(SaveCredential(credential=StaticBearerCredentialState(
        connector_id="weather", bearer_token="old-secret",
    )))
    fixture.discovery.block = True
    fixture.discovery.results["weather"].append(_success("weather", "stale") if result_kind == "success" else _failure("weather"))
    queries = DownstreamConnectorQueries(fixture.definitions, fixture.credentials, fixture.catalogs, fixture.health, fixture.publishing)
    lifecycle = DownstreamConnectorCatalogLifecycle(
        fixture.discovery, fixture.unit_of_work, queries, fixture,
    )
    task = asyncio.create_task(lifecycle.refresh("weather") if entrypoint == "manual" else fixture.coordinator.refresh_connector("weather"))
    await fixture.discovery.started.wait()
    current = _success("weather", "current").snapshot
    health = ConnectorHealthy(connector_id="weather", checked_at=NOW)
    if concurrent_change == "reauthorization":
        await fixture.unit_of_work.replace(ReplaceDownstreamConnectorAggregate(
            expected_generation=await fixture.unit_of_work.configuration_generation("weather"),
            native_identities=(), definition=definition,
            credential=ReplaceCredential(credential=StaticBearerCredentialState(connector_id="weather", bearer_token="new-secret")),
            catalog=ReplaceCatalog(snapshot=current), health=ReplaceHealth(health=health),
            activation=PreserveActivation(), publication=PreservePublication(),
        ))
    else:
        await fixture.unit_of_work.apply_discovery(ApplyDiscoveredCatalog(
            admission=await fixture.unit_of_work.admit_discovery("weather"),
            native_identities=(), connector_id="weather", catalog=current,
            health=health, operation_names=("current",),
        ))
    events_before = await fixture.events.list_after(0, 100)
    fixture.discovery.release.set()
    if entrypoint == "manual":
        with pytest.raises(ObsoleteDownstreamCatalogError):
            await task
    else:
        await task
    catalog = await fixture.catalogs.get(ConnectorIdQuery(connector_id="weather"))
    assert isinstance(catalog, ToolCatalogFound)
    assert catalog.snapshot == current
    assert (await fixture.health.get(ConnectorIdQuery(connector_id="weather"))).health == health
    assert await fixture.events.list_after(0, 100) == events_before
    assert "old-secret" not in str(events_before)
    assert "new-secret" not in str(events_before)
