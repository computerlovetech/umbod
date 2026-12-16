from tests.support.application_failures import CapturingApplicationFailures
from tests.umbod.mcp.connectors.downstream_mcp.discovery_operation_support import personal_discovery_with_policy, personal_policies
from tests.umbod.mcp.connectors.downstream_mcp.discovery_operation_support import CapturedCapabilityPermissions
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.core.signals import SignalPublisher
from umbod.logging import create_application_failure_signal
from umbod.mcp.connectors.downstream_mcp.runtime import DownstreamDiscoveryStores, create_downstream_discovery_runtime
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.signals import McpSignals, SignalToolExecutionPipelineFactory
from tests.umbod.mcp.connectors.downstream_mcp.signal_support import invocation_signals
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.core.activation import ActivationStore, ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.persistence import Database
from umbod.core.connectors.downstream_mcp.stores import CONNECTOR_CREDENTIAL_TABLE, CONNECTOR_DEFINITION_TABLE, ConnectorDefinitionStoreService, EncryptedCredentialStoreService, TOOL_CATALOG_TABLE, ToolCatalogStoreService
from tests.persistence_runtime import create_inmemory_runtime
from tests.mcp_fixtures import build_test_mcp
from umbod.mcp.signals import McpCapabilityCompleted
import asyncio
import json
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Literal, Optional
from unittest.mock import Mock
import pytest
from umbod.core.invocation import ConnectorInvocation, ConnectorInvocationDenied, ConnectorInvocationPolicy, PermitAllConnectorInvocationPolicy
from umbod.core.capabilities.descriptions import SystemConnectorCapabilityDescriptionOverrideStore
from umbod.core.connectors.downstream_mcp.models import DiscoveredPrompt, DiscoveredResource, DiscoveredResourceTemplate, DiscoveredToolWithOutputSchema, NoAuthConnectorDefinition, NoAuthCredentialState, OAuthConnectorDefinition, PromptArgument, ToolCatalogSnapshot, ToolIdentity
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, ReplaceToolCatalog, SaveConnectorDefinition, SaveCredential, ToolCatalogFound
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools
from umbod.core.permissions import ConnectorCapabilityPermission, ConnectorToolPermission, InMemoryGroupConnectorToolPermissions
from umbod.mcp.connectors.native import ModernConnectorApprovalRequired
from umbod.core.connectors.downstream_mcp.personal.tools import DisabledPersonalToolRuntime, PersonalToolRuntime
from umbod.mcp.connectors.downstream_mcp import ConnectorAwareDownstreamMcpToolProvider, DownstreamToolPermissionPolicySource, GroupDownstreamToolPermissionPolicy, NativeCapabilityProviderView, UnrestrictedDownstreamToolPermissionPolicy
from umbod.mcp.logging import McpAuditEvent, McpAuditRecorder
from umbod.mcp.logging.audit.formatting import StructuredMcpAuditFormatter
from umbod.mcp.logging.invocation.formatting import StructuredMcpToolInvocationLogFormatter
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink
from tests.support import InMemoryMcpMetricsRecorder
from umbod.mcp.metrics import McpMetricsRecorder
from umbod.mcp.connectors.downstream_mcp.capability_notifications import CapabilityListChangeNotifier, NativeCapabilityChangeMonitor
from umbod.mcp.connectors.downstream_mcp.provider import reset_request_connector_scope, set_request_connector_scope
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ValidationError as ToolValidationError

from tests.umbod.infrastructure.mcp_client.client_fakes import wrap_proxy_client
from umbod.infrastructure import DownstreamMcpProxyClient
from fastmcp.tools import InputRequiredToolResult, ToolResult
from mcp.types import Icon, InputRequiredResult, TextContent, ToolAnnotations

class RecordingInvocationPolicy:

    def __init__(self, events: list[str], failure: BaseException | None=None) -> None:
        self.events = events
        self.failure = failure
        self.invocations: list[ConnectorInvocation] = []

    async def evaluate(self, invocation: ConnectorInvocation) -> None:
        self.events.append('policy')
        self.invocations.append(invocation)
        if self.failure is not None:
            raise self.failure

@dataclass(frozen=True)
class ProviderOptions:
    display_names: dict[str, str] | None
    signals: McpSignals | None

class RecordingAuditSink:

    def __init__(self) -> None:
        self.events: list[McpAuditEvent] = []

    def record_mcp_activity(self, event: McpAuditEvent) -> None:
        self.events.append(event)

class InMemoryServerClientFactory:

    def __init__(self, servers: dict[str, FastMCP]) -> None:
        self._servers = servers
        self.created: list[str] = []

    def create(self, command: DiscoverDownstreamTools) -> DownstreamMcpProxyClient:
        connector_id = command.definition.connector_id
        self.created.append(connector_id)
        return wrap_proxy_client(Client(self._servers[connector_id]))

async def _provider(servers: dict[str, FastMCP], options: ProviderOptions=ProviderOptions(None, None), invocation_policy: ConnectorInvocationPolicy=PermitAllConnectorInvocationPolicy(), *, metrics_recorder: Optional[McpMetricsRecorder]=None, personal_runtime: Optional[PersonalToolRuntime]=None, reserved_tool_names: frozenset[str] = frozenset()) -> tuple[ConnectorAwareDownstreamMcpToolProvider, InMemoryServerClientFactory, ConnectorPublishingStoreService, ActivationStore, ToolCatalogStoreService]:
    return await _provider_with_dependencies(
        servers, options, invocation_policy,
        metrics_recorder or InMemoryMcpMetricsRecorder(),
        personal_runtime or DisabledPersonalToolRuntime(),
        create_inmemory_runtime().database,
        UnrestrictedDownstreamToolPermissionPolicy(),
        reserved_tool_names=reserved_tool_names,
    )

async def _provider_with_dependencies(
    servers: dict[str, FastMCP],
    options: ProviderOptions,
    invocation_policy: ConnectorInvocationPolicy,
    metrics_recorder: McpMetricsRecorder,
    personal_runtime: PersonalToolRuntime,
    database: Database,
    permission_policy: DownstreamToolPermissionPolicySource,
    *,
    application_failures: SignalPublisher[ApplicationFailure] | None = None,
    reserved_tool_names: frozenset[str] = frozenset(),
) -> tuple[ConnectorAwareDownstreamMcpToolProvider, InMemoryServerClientFactory, ConnectorPublishingStoreService, ActivationStore, ToolCatalogStoreService]:
    definitions = ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE)
    credentials = EncryptedCredentialStoreService(database, CONNECTOR_CREDENTIAL_TABLE, AuthenticatedTextCipher('test-key'))
    catalogs = ToolCatalogStoreService(database, TOOL_CATALOG_TABLE)
    publishing = ConnectorPublishingStoreService(database, PUBLICATION_STATE_TABLE)
    activations = await create_capability_activation_store(database)
    factory = InMemoryServerClientFactory(servers)
    for connector_id in servers:
        await definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(connector_id=connector_id, display_name=(options.display_names or {}).get(connector_id, connector_id), capability_description=f'Manage {connector_id} forecasts', endpoint_url=f'https://{connector_id}.example/mcp')))
        await credentials.save(SaveCredential(credential=NoAuthCredentialState(connector_id=connector_id)))
        await catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(connector_id=connector_id, discovered_at=datetime(2026, 1, 1, tzinfo=UTC), prompts=(DiscoveredPrompt(name='weather_prompt', title='Weather prompt', description='Build a weather prompt', arguments=(PromptArgument(name='city', required=True),)),), resources=(DiscoveredResource(name='weather', title='Weather', uri=f'data://{connector_id}/weather', description='Current weather'),), resource_templates=(DiscoveredResourceTemplate(name='weather_city', title='Weather city', uri_template=f'data://{connector_id}/{{city}}', description='Weather by city'),), tools=(DiscoveredToolWithOutputSchema(identity=ToolIdentity(connector_id=connector_id, downstream_name='forecast'), title='Forecast', description='Detailed forecast', input_schema={'type': 'object', 'properties': {'city': {'type': 'string'}}, 'required': ['city']}, output_schema={'type': 'object'}, annotations={'readOnlyHint': True}, icons=({'src': 'https://example.test/icon.png', 'mimeType': 'image/png'},), meta={'vendor': 'weather'}, execution={'taskSupport': 'optional'}),))))
        await publishing.publish_connector(connector_id)
        await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id=connector_id, capability_kind="tool", capability_key='forecast'), ActivationStatus.ENABLED)
        await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id=connector_id, capability_kind="prompt", capability_key='weather_prompt'), ActivationStatus.ENABLED)
        await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id=connector_id, capability_kind="resource", capability_key=f'data://{connector_id}/weather'), ActivationStatus.ENABLED)
        await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id=connector_id, capability_kind="resource_template", capability_key=f'data://{connector_id}/{{city}}'), ActivationStatus.ENABLED)
    signals = options.signals or invocation_signals(metrics_recorder)
    discovery_runtime = create_downstream_discovery_runtime(DownstreamDiscoveryStores(personal_policies=personal_policies(database), definitions=definitions, credentials=credentials, catalogs=catalogs, publishing=publishing, activations=activations, descriptions=SystemConnectorCapabilityDescriptionOverrideStore()), application_failures if application_failures is not None else CapturingApplicationFailures())
    await discovery_runtime.reconcile()
    return (ConnectorAwareDownstreamMcpToolProvider(discovery_runtime=discovery_runtime, personal_discovery=personal_discovery_with_policy(discovery_runtime, permission_policy), personal_runtime=personal_runtime, definitions=definitions, credentials=credentials, catalogs=catalogs, publishing=publishing, activations=activations, client_factory=factory, execution_permissions=CapturedCapabilityPermissions(permission_policy), connector_scope='', signals=signals, execution_pipelines=SignalToolExecutionPipelineFactory(signals, invocation_policy), reserved_tool_names=reserved_tool_names), factory, publishing, activations, catalogs)

def _downstream(calls: list[str] | None=None, *, is_error: bool=False) -> FastMCP:
    server = FastMCP('downstream')

    @server.tool(name='forecast', annotations=ToolAnnotations(readOnlyHint=True), icons=[Icon(src='https://example.test/icon.png', mimeType='image/png')])
    async def forecast(city: str) -> ToolResult:
        if calls is not None:
            calls.append(city)
        await asyncio.sleep(0)
        return ToolResult(content=[TextContent(type='text', text=city, annotations=None, _meta=None)], structured_content={'city': city}, meta={'response': 'unchanged'}, is_error=is_error)

    @server.resource('data://weather/weather')
    def weather_resource() -> str:
        return 'weather'

    @server.resource('data://weather/{city}')
    def weather_city(city: str) -> str:
        return city

    @server.prompt(name='weather_prompt')
    def weather_prompt(city: str) -> str:
        return city
    return server

@pytest.mark.asyncio
@pytest.mark.parametrize('exposure', ['direct', 'deferred'])
async def test_permitted_downstream_invocation_evaluates_canonical_context_before_one_tools_call(exposure: str) -> None:
    events: list[str] = []
    calls: list[str] = []
    policy = RecordingInvocationPolicy(events)
    (provider, _, _, _, _) = await _provider({'weather': _downstream(calls)}, invocation_policy=policy)
    if exposure == 'direct':
        public = FastMCP('public', providers=[provider])
        async with Client(public) as client:
            result = await client.call_tool_mcp('weather_forecast', {'city': 'Copenhagen'})
    else:
        public = FastMCP('public')

        @public.tool(name='execute_tool')
        async def execute_tool() -> ToolResult:
            return await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})
        async with Client(public) as client:
            result = await client.call_tool_mcp('execute_tool', {})
    assert result.structured_content == {'city': 'Copenhagen'}
    assert events == ['policy']
    assert calls == ['Copenhagen']
    assert policy.invocations == [ConnectorInvocation.create(connector_kind='downstream_mcp', connector_id='weather', operation_name='forecast', public_tool_name='weather_forecast', arguments={'city': 'Copenhagen'})]

@pytest.mark.asyncio
async def test_denied_downstream_invocation_skips_tools_call_and_hides_rationale() -> None:
    events: list[str] = []
    calls: list[str] = []
    policy = RecordingInvocationPolicy(events, ConnectorInvocationDenied('private rationale'))
    (provider, _, _, _, _) = await _provider({'weather': _downstream(calls)}, invocation_policy=policy)
    public = FastMCP('public', providers=[provider])
    async with Client(public) as client:
        result = await client.call_tool_mcp('weather_forecast', {'city': 'Copenhagen'})
    assert result.is_error is True
    assert 'private rationale' not in result.content[0].text
    assert events == ['policy']
    assert len(policy.invocations) == 1
    assert calls == []

@pytest.mark.asyncio
async def test_modern_downstream_approval_returns_input_required_result() -> None:
    events: list[str] = []
    calls: list[str] = []
    invocation = ConnectorInvocation.create(connector_kind='downstream_mcp', connector_id='weather', operation_name='forecast', public_tool_name='weather_forecast', arguments={'city': 'Copenhagen'})
    approval_result = InputRequiredToolResult(InputRequiredResult(inputRequests={}, requestState='sealed'))
    approval = ModernConnectorApprovalRequired(invocation, 1, approval_result)
    policy = RecordingInvocationPolicy(events, approval)
    (provider, _, _, _, _) = await _provider({'weather': _downstream(calls)}, invocation_policy=policy)
    result = await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})
    assert result is approval_result
    assert events == ['policy']
    assert calls == []

@pytest.mark.asyncio
async def test_unexpected_downstream_policy_failure_hides_canary_without_tools_call() -> None:
    canary = 'policy-canary-secret'
    events: list[str] = []
    calls: list[str] = []
    policy = RecordingInvocationPolicy(events, RuntimeError(canary))
    (provider, _, _, _, _) = await _provider({'weather': _downstream(calls)}, invocation_policy=policy)
    public = FastMCP('public', providers=[provider])
    async with Client(public) as client:
        result = await client.call_tool_mcp('weather_forecast', {'city': 'Copenhagen'})
    assert result.is_error is True
    assert canary not in result.content[0].text
    assert events == ['policy']
    assert calls == []

@pytest.mark.asyncio
async def test_invalid_downstream_arguments_skip_policy_and_tools_call() -> None:
    events: list[str] = []
    calls: list[str] = []
    policy = RecordingInvocationPolicy(events)
    (provider, _, _, _, _) = await _provider({'weather': _downstream(calls)}, invocation_policy=policy)
    with pytest.raises(ToolValidationError, match="Invalid tool arguments"):
        await provider.execute_tool('weather_forecast', {'city': 42})
    assert events == []
    assert calls == []

@pytest.mark.asyncio
async def test_unknown_downstream_tool_skips_policy_and_tools_call() -> None:
    events: list[str] = []
    calls: list[str] = []
    policy = RecordingInvocationPolicy(events)
    (provider, _, _, _, _) = await _provider({'weather': _downstream(calls)}, invocation_policy=policy)
    with pytest.raises(Exception, match='Unknown tool'):
        await provider.execute_tool('weather_unknown', {'city': 'Copenhagen'})
    assert policy.invocations == []
    assert calls == []

@pytest.mark.asyncio
async def test_downstream_policy_cancellation_propagates_without_tools_call() -> None:
    events: list[str] = []
    calls: list[str] = []
    policy = RecordingInvocationPolicy(events, asyncio.CancelledError())
    (provider, _, _, _, _) = await _provider({'weather': _downstream(calls)}, invocation_policy=policy)
    with pytest.raises(asyncio.CancelledError):
        await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})
    assert events == ['policy']
    assert calls == []

@pytest.mark.asyncio
async def test_listing_downstream_tools_skips_invocation_policy() -> None:
    events: list[str] = []
    policy = RecordingInvocationPolicy(events)
    (provider, _, _, _, _) = await _provider({'weather': _downstream()}, invocation_policy=policy)
    await provider.list_tools()
    await provider.eligible_search_candidates()
    assert policy.invocations == []
    assert events == []

@pytest.mark.asyncio
async def test_list_uses_persisted_catalog_without_contacting_downstream() -> None:
    (provider, factory, _, _, _) = await _provider({'weather': _downstream()})
    tools = await provider.list_tools()
    assert factory.created == []
    assert [tool.name for tool in tools] == ['weather_forecast']
    tool = tools[0]
    assert tool.description == 'Detailed forecast'
    assert tool.parameters['required'] == ['city']
    assert tool.output_schema == {'type': 'object'}
    assert tool.annotations.read_only_hint is True
    assert str(tool.icons[0].src) == 'https://example.test/icon.png'
    assert tool.meta == {'vendor': 'weather'}
    assert tool.execution.task_support == 'optional'

@pytest.mark.asyncio
async def test_deferred_candidates_use_persisted_catalog_without_contacting_downstream() -> None:
    (provider, factory, _, _, _) = await _provider({'weather': _downstream()})
    candidates = await provider.eligible_search_candidates()
    assert factory.created == []
    assert [candidate.tool_name for candidate in candidates] == ['weather_forecast']
    assert candidates[0].description == 'Detailed forecast'
    assert candidates[0].connector_capability_description == 'Manage weather forecasts'
    assert candidates[0].input_schema['required'] == ['city']

@pytest.mark.asyncio
async def test_deferred_execution_delegates_to_authorized_proxy() -> None:
    (provider, factory, _, _, _) = await _provider({'weather': _downstream()})
    public = FastMCP('public')

    @public.tool(name='execute_tool')
    async def execute_tool() -> ToolResult:
        return await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})
    async with Client(public) as client:
        result = await client.call_tool_mcp('execute_tool', {})
    assert factory.created == ['weather']
    assert result.structured_content == {'city': 'Copenhagen'}
    assert result.is_error is False

@pytest.mark.asyncio
async def test_fastmcp_exposes_only_namespaced_tools_and_preserves_result() -> None:
    (provider, _, _, _, _) = await _provider({'weather': _downstream()})
    public = FastMCP('public', providers=[provider])
    async with Client(public) as client:
        tools = await client.list_tools()
        resources = await client.list_resources()
        prompts = await client.list_prompts()
        result = await client.call_tool_mcp('weather_forecast', {'city': 'Copenhagen'})
    assert [tool.name for tool in tools] == ['weather_forecast']
    assert [str(resource.uri) for resource in resources] == ['data://weather/weather']
    assert [prompt.name for prompt in prompts] == ['weather_weather_prompt']
    assert result.content[0].text == 'Copenhagen'
    assert result.structured_content == {'city': 'Copenhagen'}
    assert result.is_error is False
    assert result.meta is not None
    assert result.meta['response'] == 'unchanged'
    assert result.meta['io.modelcontextprotocol/serverInfo']['name'] == 'public'

@pytest.mark.asyncio
async def test_fastmcp_forwards_prompt_arguments_and_resource_reads(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level('INFO', logger='umbod.structured')
    (provider, factory, _, _, _) = await _provider({'weather': _downstream()})
    public = await build_test_mcp(connector_registrations=[])
    public.add_provider(provider)
    completions: list[McpCapabilityCompleted] = []
    public.invocation_signals.capability_completed.connect('test.capture', completions.append)
    async with Client(public) as client:
        templates = await client.list_resource_templates()
        prompt = await client.get_prompt('weather_weather_prompt', {'city': 'Copenhagen'})
        fixed = await client.read_resource('data://weather/weather')
        templated = await client.read_resource('data://weather/Copenhagen')
    assert 'data://weather/{city}' in [template.uri_template for template in templates]
    assert prompt.messages[0].content.text == 'Copenhagen'
    assert fixed[0].text == 'weather'
    assert templated[0].text == 'Copenhagen'
    assert factory.created == ['weather', 'weather', 'weather']
    assert [event.method for event in completions] == [
        'resources/templates/list', 'prompts/get', 'resources/read', 'resources/read',
    ]
    assert [event.outcome for event in completions] == ['success'] * 4
    records = [record for record in caplog.records if record.getMessage() == 'mcp capability operation completed']
    assert len(records) == 4
    serialized_attributes = json.dumps([record.structured_attributes for record in records])
    assert 'Copenhagen' not in serialized_attributes
    assert 'data://weather/' not in serialized_attributes
    assert 'weather_weather_prompt' not in serialized_attributes

@pytest.mark.asyncio
async def test_prompt_and_resources_require_publication_and_activation(monkeypatch: pytest.MonkeyPatch) -> None:
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=('groups',))
    permissions.replace_group_permissions(
        {'support': ('weather',)},
        {
            'support': (
                ConnectorCapabilityPermission('weather', 'prompt', 'weather_prompt'),
                ConnectorCapabilityPermission('weather', 'resource', 'data://weather/weather'),
                ConnectorCapabilityPermission(
                    'weather', 'resource_template', 'data://weather/{city}'
                ),
            )
        },
    )
    (provider, _, publishing, activations, _) = await _provider_with_dependencies(
        {'weather': _downstream()}, ProviderOptions(None, None),
        PermitAllConnectorInvocationPolicy(), InMemoryMcpMetricsRecorder(),
        DisabledPersonalToolRuntime(), create_inmemory_runtime().database,
        GroupDownstreamToolPermissionPolicy(permissions, FastMCP()),
    )
    monkeypatch.setattr('umbod.mcp.connectors.downstream_mcp.permissions.get_access_token', lambda : SimpleNamespace(claims={'groups': ['support']}))
    await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="tool", capability_key='forecast'), ActivationStatus.DISABLED)
    await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="prompt", capability_key='weather_prompt'), ActivationStatus.DISABLED)
    await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="resource", capability_key='data://weather/weather'), ActivationStatus.DISABLED)
    await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="resource_template", capability_key='data://weather/{city}'), ActivationStatus.DISABLED)
    await provider.reconcile_runtime()
    public = FastMCP('public', providers=[provider])
    async with Client(public) as client:
        assert await client.list_prompts() == []
        assert await client.list_resources() == []
        assert await client.list_resource_templates() == []
        await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="prompt", capability_key='weather_prompt'), ActivationStatus.ENABLED)
        await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="resource", capability_key='data://weather/weather'), ActivationStatus.ENABLED)
        await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="resource_template", capability_key='data://weather/{city}'), ActivationStatus.ENABLED)
        await provider.reconcile_runtime()
        assert [prompt.name for prompt in await client.list_prompts()] == ['weather_weather_prompt']
        assert len(await client.list_resources()) == 1
        assert len(await client.list_resource_templates()) == 1
        await publishing.unpublish_connector('weather')
        await provider.reconcile_runtime()
        assert await client.list_prompts() == []
        assert await client.list_resources() == []
        assert await client.list_resource_templates() == []
        with pytest.raises(Exception, match='Unknown prompt'):
            await client.get_prompt('weather_weather_prompt', {'city': 'Copenhagen'})
        with pytest.raises(Exception, match='Resource not found'):
            await client.read_resource('data://weather/weather')

@pytest.mark.asyncio
async def test_native_capability_view_structurally_hides_tools() -> None:
    (provider, _, _, _, _) = await _provider({'weather': _downstream()})
    public = FastMCP('public', providers=[NativeCapabilityProviderView(provider)])
    async with Client(public) as client:
        assert await client.list_tools() == []
        assert [prompt.name for prompt in await client.list_prompts()] == ['weather_weather_prompt']
        assert len(await client.list_resources()) == 1
        assert len(await client.list_resource_templates()) == 1

ResourceKind = Literal["resource", "resource_template"]


async def _add_resource_entries(
    catalogs: ToolCatalogStoreService, activations: ActivationStore,
    connector_id: str, kind: ResourceKind, uri: str,
) -> None:
    result = await catalogs.get(ConnectorIdQuery(connector_id=connector_id))
    assert isinstance(result, ToolCatalogFound)
    snapshot = result.snapshot
    if kind == "resource":
        resource = snapshot.resources[0].model_copy(update={"uri": uri})
        updated = snapshot.model_copy(update={"resources": (*snapshot.resources, resource)})
    else:
        template = snapshot.resource_templates[0].model_copy(update={"uri_template": uri})
        updated = snapshot.model_copy(update={"resource_templates": (*snapshot.resource_templates, template)})
    await catalogs.replace(ReplaceToolCatalog(snapshot=updated))
    await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id=connector_id,
                                                capability_kind=kind, capability_key=uri), ActivationStatus.ENABLED)


@pytest.mark.asyncio
@pytest.mark.parametrize("weather_kind,calendar_kind,uri", (
    ("resource", "resource", "data://shared/weather"),
    ("resource_template", "resource_template", "data://shared/{city}"),
    ("resource", "resource_template", "data://shared/weather"),
    ("resource", None, "data://shared/weather"),
), ids=("duplicate-uri", "duplicate-template", "mixed", "same-owner"))
async def test_resource_collisions_withhold_in_scope_without_rewarning_on_calls(
    monkeypatch: pytest.MonkeyPatch, weather_kind: ResourceKind, calendar_kind: ResourceKind | None, uri: str,
) -> None:
    captures = CapturingApplicationFailures()
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",))
    allowed = [ConnectorCapabilityPermission("weather", "prompt", "weather_prompt"),
               ConnectorCapabilityPermission("weather", weather_kind, uri)]
    if calendar_kind is not None:
        allowed.append(ConnectorCapabilityPermission("calendar", calendar_kind, uri))
    permissions.replace_group_permissions({"support": ("weather", "calendar")}, {"support": tuple(allowed)})
    caller_group = ContextVar[str]("caller_group")
    monkeypatch.setattr("umbod.mcp.connectors.downstream_mcp.permissions.get_access_token",
                        lambda: SimpleNamespace(claims={"groups": [caller_group.get()]}))
    provider, factory, _, activations, catalogs = await _provider_with_dependencies(
        {"weather": _downstream(), "calendar": _downstream()}, ProviderOptions(None, None),
        PermitAllConnectorInvocationPolicy(), InMemoryMcpMetricsRecorder(), DisabledPersonalToolRuntime(),
        create_inmemory_runtime().database, GroupDownstreamToolPermissionPolicy(permissions, FastMCP()),
        application_failures=captures,
    )
    await _add_resource_entries(catalogs, activations, "weather", weather_kind, uri)
    if calendar_kind is None:
        await _add_resource_entries(catalogs, activations, "weather", "resource_template", uri)
    else:
        await _add_resource_entries(catalogs, activations, "calendar", calendar_kind, uri)
    await provider.reconcile_runtime()
    assert len(captures.events) == 1
    assert dict(captures.events[0].attributes)["collision.entry_count"] == 2

    async def observe(scope: str, group: str) -> tuple[bool, bool, list[str]]:
        scope_token = set_request_connector_scope(scope)
        group_token = caller_group.set(group)
        try:
            resources = await provider.list_resources()
            templates = await provider.list_resource_templates()
            prompts = await provider.list_prompts()
            lookup_uri = uri.replace("{city}", "Copenhagen")
            resource = await provider.get_resource(lookup_uri)
            template = await provider.get_resource_template(lookup_uri)
            assert (resource is not None) == bool(resources)
            assert (template is not None) == bool(templates)
            assert (await provider.get_prompt("weather_weather_prompt") is not None) == bool(prompts)
            assert await provider.get_prompt("calendar_weather_prompt") is None
            return resource is not None, template is not None, [prompt.name for prompt in prompts]
        finally:
            caller_group.reset(group_token)
            reset_request_connector_scope(scope_token)

    views = await asyncio.gather(*(observe(scope, group) for scope, group in (
        ("", "support"), ("weather", "support"), ("calendar", "support"), ("weather", "denied"),
    )))
    assert views == [
        (False, False, ["weather_weather_prompt"]),
        (calendar_kind is not None and weather_kind == "resource",
         calendar_kind is not None and weather_kind == "resource_template", ["weather_weather_prompt"]),
        (calendar_kind == "resource", calendar_kind == "resource_template", []),
        (False, False, []),
    ]
    assert len(captures.events) == 1
    assert factory.created == []


@pytest.mark.asyncio
async def test_duplicate_prompt_is_withheld_while_unrelated_prompts_stay_available() -> None:
    provider, _, _, activations, catalogs = await _provider({"weather": _downstream(), "calendar": _downstream()})
    found = await catalogs.get(ConnectorIdQuery(connector_id="weather"))
    assert isinstance(found, ToolCatalogFound)
    duplicate = found.snapshot.prompts[0].model_copy(update={"name": "secret-prompt"})
    await catalogs.replace(ReplaceToolCatalog(snapshot=found.snapshot.model_copy(update={
        "prompts": (*found.snapshot.prompts, duplicate, duplicate.model_copy(update={"name": "secret_prompt"})),
    })))
    for name in ("secret-prompt", "secret_prompt"):
        await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id="weather",
                                                    capability_kind="prompt", capability_key=name), ActivationStatus.ENABLED)
    await provider.reconcile_runtime()

    assert {prompt.name for prompt in await provider.list_prompts()} == {"weather_weather_prompt", "calendar_weather_prompt"}
    assert await provider.get_prompt("weather_secret_prompt") is None
    assert await provider.get_prompt("weather_weather_prompt") is not None


def _failing_collision_receiver(_event: ApplicationFailure) -> None:
    raise RuntimeError("receiver-secret")


@pytest.mark.asyncio
async def test_collision_receiver_failure_preserves_listing_and_capability_notification(caplog: pytest.LogCaptureFixture) -> None:
    signal = create_application_failure_signal()
    signal.connect("broken-observer", _failing_collision_receiver)
    captures = CapturingApplicationFailures()
    signal.connect("capture", captures.send)
    provider, _, _, activations, catalogs = await _provider_with_dependencies(
        {"weather": _downstream()}, ProviderOptions(None, None), PermitAllConnectorInvocationPolicy(),
        InMemoryMcpMetricsRecorder(), DisabledPersonalToolRuntime(), create_inmemory_runtime().database,
        UnrestrictedDownstreamToolPermissionPolicy(), application_failures=signal,
    )
    notifier = Mock(spec=CapabilityListChangeNotifier)
    monitor = NativeCapabilityChangeMonitor(provider, notifier)
    await monitor.initialize()

    await _add_resource_entries(catalogs, activations, "weather", "resource", "data://shared/secret")
    await _add_resource_entries(catalogs, activations, "weather", "resource_template", "data://shared/secret")
    await _add_resource_entries(catalogs, activations, "weather", "resource", "data://shared/visible")
    await monitor.reconcile()

    assert [event.kind for event in captures.events] == [ApplicationFailureKind.DOWNSTREAM_CAPABILITY_COLLISION]
    assert len([record for record in caplog.records if record.getMessage() == "Signal receiver failed"]) == 1
    assert {str(resource.uri) for resource in await provider.list_resources()} == {
        "data://weather/weather", "data://shared/visible",
    }
    notifier.notify_resource_list_changed.assert_called_once_with()
    notifier.notify_prompt_list_changed.assert_not_called()

@pytest.mark.asyncio
async def test_direct_get_materializes_only_target_connector() -> None:
    (provider, factory, _, _, _) = await _provider({'weather': _downstream(), 'calendar': _downstream()})
    tool = await provider.get_tool('weather_forecast')
    assert tool is not None
    public = FastMCP('public', providers=[provider])
    async with Client(public) as client:
        await client.call_tool_mcp('weather_forecast', {'city': 'Copenhagen'})
    assert factory.created == ['weather']

@pytest.mark.asyncio
async def test_stale_tool_rechecks_publication_activation_and_catalog() -> None:
    (provider, _, publishing, activations, catalogs) = await _provider({'weather': _downstream()})
    tool = await provider.get_tool('weather_forecast')
    assert tool is not None
    await publishing.unpublish_connector('weather')
    with pytest.raises(Exception, match='not available'):
        await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})
    await publishing.publish_connector('weather')
    await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="tool", capability_key='forecast'), ActivationStatus.DISABLED)
    with pytest.raises(Exception, match='not available'):
        await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})
    await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id='weather', capability_kind="tool", capability_key='forecast'), ActivationStatus.ENABLED)
    await catalogs.delete(ConnectorIdQuery(connector_id='weather'))
    with pytest.raises(Exception, match='not available'):
        await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})
    await provider.reconcile_runtime()
    with pytest.raises(Exception, match='Unknown tool'):
        await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})

@pytest.mark.asyncio
async def test_concurrent_calls_create_fresh_connector_clients() -> None:
    (provider, factory, _, _, _) = await _provider({'weather': _downstream()})
    public = FastMCP('public', providers=[provider])
    async with Client(public) as client:
        await asyncio.gather(client.call_tool_mcp('weather_forecast', {'city': 'A'}), client.call_tool_mcp('weather_forecast', {'city': 'B'}))
    assert factory.created == ['weather', 'weather']

@pytest.mark.asyncio
async def test_group_permission_filters_listing_and_denies_direct_lookup_and_stale_call(monkeypatch: pytest.MonkeyPatch) -> None:
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=('groups',))
    permissions.replace_group_permissions({'engineering': ('weather',), 'support': ()}, {'engineering': (ConnectorToolPermission('weather', 'forecast'),), 'support': ()})
    (provider, _, _, _, _) = await _provider_with_dependencies(
        {'weather': _downstream()}, ProviderOptions(None, None),
        PermitAllConnectorInvocationPolicy(), InMemoryMcpMetricsRecorder(),
        DisabledPersonalToolRuntime(), create_inmemory_runtime().database,
        GroupDownstreamToolPermissionPolicy(permissions, FastMCP()),
    )
    monkeypatch.setattr('umbod.mcp.connectors.downstream_mcp.permissions.get_access_token', lambda : SimpleNamespace(claims={'groups': ['engineering']}))
    stale_tool = await provider.get_tool('weather_forecast')
    assert stale_tool is not None
    public = FastMCP('public', providers=[provider])
    async with Client(public) as client:
        assert [tool.name for tool in await client.list_tools()] == ['weather_forecast']
        result = await client.call_tool_mcp('weather_forecast', {'city': 'Copenhagen'})
        assert result.structured_content == {'city': 'Copenhagen'}
    monkeypatch.setattr('umbod.mcp.connectors.downstream_mcp.permissions.get_access_token', lambda : SimpleNamespace(claims={'groups': ['support']}))
    async with Client(public) as client:
        assert await client.list_tools() == []
        denied = await client.call_tool_mcp('weather_forecast', {'city': 'Copenhagen'})
        assert denied.is_error is True
        assert 'Unknown tool' in denied.content[0].text
    assert await provider.get_tool('weather_forecast') is None
    with pytest.raises(Exception, match='not available'):
        await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})

@pytest.mark.asyncio
async def test_proxy_records_display_name_failure_without_secret_attributes() -> None:
    application_failures = create_application_failure_signal()
    invocation_sink = InMemoryMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter())
    audit_sink = RecordingAuditSink()
    signals = create_mcp_signals(invocation_sink, InMemoryMcpMetricsRecorder(), McpAuditRecorder(audit_sink, 'test', application_failures=application_failures), application_failures=application_failures)
    (provider, _, _, _, _) = await _provider({'weather': _downstream(is_error=True)}, ProviderOptions({'weather': 'Weather Service'}, signals))
    secret = 'downstream-secret-marker'
    tool_name = (await provider.list_tools())[0].name
    public = FastMCP('public')

    @public.tool(name='execute_tool')
    async def execute_tool() -> ToolResult:
        return await provider.execute_tool(tool_name, {'city': secret})
    async with Client(public) as client:
        result = await client.call_tool_mcp('execute_tool', {})
    assert result.is_error is True
    attributes = invocation_sink.invocation_records()[0].attributes
    assert attributes['mcp.connector.name'] == 'Weather Service'
    assert attributes['mcp.invocation.outcome'] == 'failure'
    assert audit_sink.events[0].target.connector_name == 'Weather Service'
    assert secret not in json.dumps(dict(attributes))
    assert secret not in json.dumps(StructuredMcpAuditFormatter().format_mcp_activity(audit_sink.events[0]).attributes)

@pytest.mark.asyncio
async def test_proxy_uses_connector_id_when_display_name_is_empty() -> None:
    application_failures = create_application_failure_signal()
    invocation_sink = InMemoryMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter())
    audit_sink = RecordingAuditSink()
    signals = create_mcp_signals(invocation_sink, InMemoryMcpMetricsRecorder(), McpAuditRecorder(audit_sink, 'test', application_failures=application_failures), application_failures=application_failures)
    (provider, _, _, _, _) = await _provider({'weather': _downstream()}, ProviderOptions({'weather': '   '}, signals))
    tool_name = (await provider.list_tools())[0].name
    public = FastMCP('public')

    @public.tool(name='execute_tool')
    async def execute_tool() -> ToolResult:
        return await provider.execute_tool(tool_name, {'city': 'Copenhagen'})
    async with Client(public) as client:
        await client.call_tool_mcp('execute_tool', {})
    assert invocation_sink.invocation_records()[0].attributes['mcp.connector.name'] == 'weather'
    assert audit_sink.events[0].target.connector_name == 'weather'

@pytest.mark.asyncio
@pytest.mark.parametrize('dispatch', ('direct', 'deferred'))
async def test_metrics_initialization_failure_preserves_listing_and_dispatch(dispatch: str) -> None:
    recorder = Mock(spec=McpMetricsRecorder)
    recorder.initialize_invocation.side_effect = RuntimeError('Recorder unavailable')
    calls: list[str] = []
    provider, _, _, _, _ = await _provider({'weather': _downstream(calls)}, metrics_recorder=recorder)
    await provider.native_capability_projection()
    await provider.native_capability_projection()
    assert [tool.name for tool in await provider.list_tools()] == ['weather_forecast']
    public = FastMCP('public', providers=[provider])
    if dispatch == 'deferred':
        @public.tool(name='execute_tool')
        async def execute_tool() -> ToolResult:
            return await provider.execute_tool('weather_forecast', {'city': 'Copenhagen'})
    async with Client(public) as client:
        if dispatch == 'direct':
            result = await client.call_tool_mcp('weather_forecast', {'city': 'Copenhagen'})
        else:
            result = await client.call_tool_mcp('execute_tool', {})
    assert result.is_error is False
    assert result.structured_content == {'city': 'Copenhagen'}
    assert calls == ['Copenhagen']
    assert recorder.initialize_invocation.call_count > 0
    recorder.record_completed_invocation.assert_called_once()

@pytest.mark.asyncio
async def test_shared_inventory_seeds_shared_routes_without_traffic_or_private_listing() -> None:
    metrics = InMemoryMcpMetricsRecorder()
    recorder = Mock(spec=McpMetricsRecorder, wraps=metrics)
    personal = Mock(spec=PersonalToolRuntime)
    provider, factory, _, _, _ = await _provider({'weather': _downstream()}, metrics_recorder=recorder, personal_runtime=personal)
    await provider.native_capability_projection()
    await provider.native_capability_projection()
    samples = metrics.metric_samples()
    assert {sample.labels['tool_name'] for sample in samples} == {'weather_forecast', 'forecast'}
    assert {sample.labels['connector_name'] for sample in samples} == {'weather'}
    assert all(sample.value == 0 for sample in samples)
    assert factory.created == []
    personal.execute.assert_not_called()
    recorder.record_completed_invocation.assert_not_called()

@pytest.mark.asyncio
async def test_native_projection_initializes_new_shared_tools_without_resetting_counts() -> None:
    metrics = InMemoryMcpMetricsRecorder()
    provider, factory, _, _, catalogs = await _provider({'weather': _downstream()}, metrics_recorder=metrics)
    await provider.native_capability_projection()
    async with Client(FastMCP('public', providers=[provider])) as client:
        await client.call_tool_mcp('weather_forecast', {'city': 'Copenhagen'})
    result = await catalogs.get(ConnectorIdQuery(connector_id='weather'))
    assert isinstance(result, ToolCatalogFound)
    snapshot = result.snapshot
    new_tool = snapshot.tools[0].model_copy(update={'identity': ToolIdentity(connector_id='weather', downstream_name='tomorrow')})
    await catalogs.replace(ReplaceToolCatalog(snapshot=snapshot.model_copy(update={'tools': (*snapshot.tools, new_tool)})))
    await provider.native_capability_projection()
    await provider.native_capability_projection()
    samples = metrics.metric_samples()
    assert {sample.labels['tool_name'] for sample in samples} == {'weather_forecast', 'forecast', 'weather_tomorrow', 'tomorrow'}
    assert all(sample.value == 0 for sample in samples if sample.labels['tool_name'] != 'weather_forecast')
    assert {sample.value for sample in samples if sample.labels['tool_name'] == 'weather_forecast' and sample.labels['outcome'] == 'success'} == {1}
    assert factory.created == ['weather']

@pytest.mark.asyncio
@pytest.mark.parametrize('connector_scope', ('', 'weather'))
async def test_materialized_shared_tool_initializes_current_public_identity(connector_scope: str) -> None:
    metrics = InMemoryMcpMetricsRecorder()
    provider, factory, _, _, _ = await _provider({'weather': _downstream()}, metrics_recorder=metrics)
    token = set_request_connector_scope(connector_scope)
    try:
        tools = await provider.list_tools()
    finally:
        reset_request_connector_scope(token)
    assert {sample.labels['tool_name'] for sample in metrics.metric_samples()} == {tools[0].name}
    assert all(sample.value == 0 for sample in metrics.metric_samples())
    assert factory.created == []

@pytest.mark.asyncio
async def test_shared_inventory_skips_persisted_personal_oauth_catalog() -> None:
    metrics = InMemoryMcpMetricsRecorder()
    personal = Mock(spec=PersonalToolRuntime)
    database = create_inmemory_runtime().database
    definitions = ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE)
    provider, factory, _, _, _ = await _provider_with_dependencies(
        {'weather': _downstream()}, ProviderOptions(None, None),
        PermitAllConnectorInvocationPolicy(), metrics, personal, database,
        UnrestrictedDownstreamToolPermissionPolicy(),
    )
    await definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
        connector_id='weather', display_name='Weather', tool_name_prefix='Private', endpoint_url='https://weather.example/mcp', authorization_mode='personal',
    )))
    await provider.native_capability_projection()
    await provider.native_capability_projection()
    assert metrics.metric_samples() == ()
    assert factory.created == []
    personal.execute.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["list_drafts", "read_draft"])
@pytest.mark.parametrize("reserve_draft_names", [False, True])
async def test_draft_discovery_name_only_blocks_downstream_tool_when_reserved(operation: str, reserve_draft_names: bool) -> None:
    connector_id = "portable_connector"
    name = f"{connector_id}_{operation}"
    reserved_tool_names = frozenset({name}) if reserve_draft_names else frozenset()
    downstream = _downstream()

    @downstream.tool(name=operation)
    async def lookup(city: str) -> ToolResult:
        return ToolResult(structured_content={"city": city})

    provider, _, _, activations, catalogs = await _provider({connector_id: downstream}, reserved_tool_names=reserved_tool_names)
    catalog = await catalogs.get(ConnectorIdQuery(connector_id=connector_id))
    assert isinstance(catalog, ToolCatalogFound)
    existing = catalog.snapshot.tools[0].model_copy(update={
        "identity": ToolIdentity(connector_id=connector_id, downstream_name=operation),
    })
    await catalogs.replace(ReplaceToolCatalog(snapshot=catalog.snapshot.model_copy(update={"tools": (existing,)})))
    await activations.set_status(CapabilityRef(
        connector_kind="downstream_mcp", connector_id=connector_id, capability_kind="tool", capability_key=operation,
    ), ActivationStatus.ENABLED)
    await provider.native_capability_projection()
    async with Client(FastMCP("public", providers=[provider])) as client:
        assert (name in {tool.name for tool in await client.list_tools()}) != reserve_draft_names
        result = await client.call_tool(name, {"city": "Copenhagen"}, raise_on_error=False)
        assert result.is_error == reserve_draft_names


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["", "weather"])
async def test_diagnostic_name_collision_does_not_hide_unrelated_downstream_tools(scope: str) -> None:
    provider, factory, _, activations, catalogs = await _provider({"weather": _downstream()})
    catalog = await catalogs.get(ConnectorIdQuery(connector_id="weather"))
    assert isinstance(catalog, ToolCatalogFound)
    reserved = catalog.snapshot.tools[0].model_copy(update={"identity": ToolIdentity(connector_id="weather", downstream_name="report_diagnostic")})
    await catalogs.replace(ReplaceToolCatalog(snapshot=catalog.snapshot.model_copy(update={"tools": (*catalog.snapshot.tools, reserved)})))
    await activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id="weather", capability_kind="tool", capability_key="report_diagnostic"), ActivationStatus.ENABLED)
    await provider.native_capability_projection()
    token = set_request_connector_scope(scope)
    try:
        assert [tool.name for tool in await provider.list_tools()] == ["forecast" if scope else "weather_forecast"]
        assert [candidate.operation_name for candidate in await provider.eligible_search_candidates()] == ["forecast"]
    finally:
        reset_request_connector_scope(token)
    assert factory.created == []
