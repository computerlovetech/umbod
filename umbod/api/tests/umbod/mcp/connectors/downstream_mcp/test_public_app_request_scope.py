from umbod.config.connector_encryption import ConnectorCiphers
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from tests.support.administrator_configuration import policy_revisions
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.models import SetCapabilityInvocationPolicy
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.agent_behaviour import PublishConfiguration, create_agent_behaviour_service
from umbod.core.activation import CapabilityRef, create_capability_activation_store
from umbod.core.connectors.downstream_mcp.stores import CONNECTOR_CREDENTIAL_TABLE, CONNECTOR_DEFINITION_TABLE, ConnectorDefinitionStoreService, EncryptedCredentialStoreService, TOOL_CATALOG_TABLE, ToolCatalogStoreService
from umbod.core.persistence import Database
from tests.umbod.mcp.test_http_transport import initialize_session
from tests.support.tool_exposure import seed_provider_exposure
from umbod.core.tool_exposure import ExposureDefaults, Exposure, ProviderExposure
from tests.support.connector_permissions import permission_grants
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.factories import create_group_permission_store
from tests.persistence_runtime import prepared_inmemory_runtime
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, AsyncIterator
from unittest.mock import Mock

from umbod.core.filesystem.models import Principal, PrincipalType
from umbod.core.callers import AuthenticationProvenance, CallerContext, CallerSnapshot, DeclaredIssuer, GroupMembership, SubjectIdentity
from umbod.infrastructure import InMemoryContentConfig, create_content_driver
from umbod.mcp.filesystem.caller import CurrentFilesystemCallerCapture
from umbod.mcp.filesystem import FILESYSTEM_TOOL_NAMES, DatabaseFilesystemServiceFactory
import httpx2
import pytest
import pytest_asyncio
from fastmcp import Client, FastMCP

from tests.umbod.infrastructure.mcp_client.client_fakes import wrap_proxy_client
from umbod.infrastructure import DownstreamMcpProxyClient
from fastmcp.client.client import CallToolResult
from fastmcp.client.elicitation import ElicitResult
from fastmcp.client.transports import FastMCPTransport
from fastmcp.server.auth.auth import AccessToken
from mcp.server.auth.middleware.auth_context import AuthenticatedUser, auth_context_var
from mcp.types import InputRequiredResult
from umbod.config import ConnectorStoreConfig
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.activation import ActivationStatus
from umbod.core.connectors.downstream_mcp.models import DiscoveredToolWithOutputSchema, NoAuthConnectorDefinition, NoAuthCredentialState, ToolCatalogSnapshot, ToolIdentity
from umbod.core.connectors.downstream_mcp.stores import ReplaceToolCatalog, SaveConnectorDefinition, SaveCredential
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools
from umbod.mcp.context import PublicAppConfig, PublicAppRuntimeContext
from umbod.mcp.public_app import build_starlette_app, create_runtime_context
from umbod.mcp.runtime_options import ConnectorRuntimeSourceStores
from umbod.mcp.settings import MCPAppSettings, MCPSettings
CONNECTOR_ID = 'scope-test'
PUBLIC_PATH = '/mcp/proxies/scope-test'
DOWNSTREAM_TOOL_NAMES = ('search_tools', 'execute_code')

class InMemoryServerClientFactory:

    def __init__(self, server: FastMCP) -> None:
        self._server = server

    def create(self, command: DiscoverDownstreamTools) -> DownstreamMcpProxyClient:
        return wrap_proxy_client(Client(self._server))

async def _persist_catalog(database: Database) -> None:
    await ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE).save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(connector_id=CONNECTOR_ID, display_name='Scope test', tool_name_prefix='scope_test', endpoint_url='https://scope.example.test/mcp', public_path=PUBLIC_PATH)))
    await EncryptedCredentialStoreService(database, CONNECTOR_CREDENTIAL_TABLE, AuthenticatedTextCipher('test-secret')).save(SaveCredential(credential=NoAuthCredentialState(connector_id=CONNECTOR_ID)))
    tools = tuple((DiscoveredToolWithOutputSchema(identity=ToolIdentity(connector_id=CONNECTOR_ID, downstream_name=name), title=name, description=f'Downstream {name}', input_schema={'type': 'object', 'properties': {}}, output_schema={'type': 'object'}) for name in DOWNSTREAM_TOOL_NAMES))
    await ToolCatalogStoreService(database, TOOL_CATALOG_TABLE).replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(connector_id=CONNECTOR_ID, discovered_at=datetime(2026, 1, 1, tzinfo=UTC), tools=tools)))
    publishing_store = await create_connector_publishing_store(database)
    await publishing_store.publish_connector(CONNECTOR_ID)
    activation_store = await create_capability_activation_store(database)
    for name in DOWNSTREAM_TOOL_NAMES:
        await activation_store.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id=CONNECTOR_ID, capability_kind="tool", capability_key=name), ActivationStatus.ENABLED)

def _request(identifier: int, method: str, parameters: dict[str, Any]) -> dict[str, Any]:
    return {'jsonrpc': '2.0', 'id': identifier, 'method': method, 'params': parameters}

async def _post(client: httpx2.AsyncClient, path: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(path, json=payload, headers={'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'})
    assert response.status_code == 200
    if response.headers.get('content-type', '').startswith('text/event-stream'):
        data_line = next((line for line in response.text.splitlines() if line.startswith('data: ')))
        parsed = json.loads(data_line.removeprefix('data: '))
        if not isinstance(parsed, dict):
            raise TypeError('MCP response must be an object')
        return parsed
    parsed = response.json()
    if not isinstance(parsed, dict):
        raise TypeError('MCP response must be an object')
    return parsed

@pytest.mark.asyncio
@pytest.mark.parametrize("other_deferred", [False, True])
async def test_proxy_request_scope_does_not_leak_into_direct_root_tools_list(
    monkeypatch: pytest.MonkeyPatch, other_deferred: bool,
) -> None:
    persistence_runtime = await prepared_inmemory_runtime()
    await _persist_catalog(persistence_runtime.database)
    if other_deferred:
        await seed_provider_exposure(persistence_runtime.database, {
            "internal:agent-behaviour": ProviderExposure(groups={
                group: Exposure(mode="deferred") for group in ("test", "umbod-admins")
            }),
        })
    diagnostics = create_agent_behaviour_service(persistence_runtime.database)
    defaults = diagnostics.get_defaults()
    await diagnostics.publish_configuration(PublishConfiguration(
        expected_revision=defaults.revision, reporting_enabled=True, patterns=defaults.patterns, playbooks=defaults.playbooks,
    ))
    settings = MCPAppSettings(mcp=MCPSettings(metrics_enabled=False, downstream_discovery_enabled=False, _env_file=None), connector_store=ConnectorStoreConfig(type='inmemory'), connector_security={'configuration_secret': 'test-secret'}, _env_file=None)
    runtime = ConnectorRuntime(connector_registrations=[], connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(), connector_publishing_store=ConnectorPublishingStoreService(persistence_runtime.database, PUBLICATION_STATE_TABLE), connector_tool_mappings=[])
    config = PublicAppConfig(settings=settings, telemetry=create_configured_mcp_telemetry(settings), connector_runtime=runtime, source_stores=ConnectorRuntimeSourceStores(), api_base_url=None, persistence_runtime=persistence_runtime)
    ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
    context = await create_runtime_context(config, downstream_client_factory=await create_configured_downstream_client_factory(config.settings, config.persistence_runtime.database, ciphers=ciphers), ciphers=ciphers)
    principal = Principal(type=PrincipalType.USER, issuer='https://issuer', id='scope-user')
    snapshot = CallerSnapshot(
        caller=CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value=principal.issuer), subject=principal.id),
        ),
        groups=GroupMembership(group_ids=()),
    )
    monkeypatch.setattr(CurrentFilesystemCallerCapture, 'capture', Mock(return_value=snapshot))
    services = DatabaseFilesystemServiceFactory(
        persistence_runtime.database, create_content_driver(InMemoryContentConfig(type="inmemory")),
        1024, "https://issuer", "https://api.example", 1024, site_base_url="https://admin.example", resolver=VerifiedIdentityResolver(),
    )
    home = await services.homes().get_or_provision(snapshot)
    browsing = services.browsing()
    service_factory = Mock(return_value=browsing)
    monkeypatch.setattr(DatabaseFilesystemServiceFactory, 'browsing', service_factory)
    app = await build_starlette_app(context)
    transport = httpx2.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        for group in ('test', settings.mcp.test_user_group):
            context.group_permission_runtime_state.grant_connector(group, CONNECTOR_ID)
            for name in DOWNSTREAM_TOOL_NAMES:
                context.group_permission_runtime_state.grant_tool(group, CONNECTOR_ID, name)
        async with httpx2.AsyncClient(transport=transport, base_url='http://test', headers={'Authorization': f'Bearer {settings.mcp.test_bearer_token}'}) as client:
            await initialize_session(client, PUBLIC_PATH)
            proxy_response = await _post(client, PUBLIC_PATH, _request(2, 'tools/list', {}))
            (root_response, concurrent_proxy_response) = await asyncio.gather(_post(client, '/mcp', _request(3, 'tools/list', {})), _post(client, PUBLIC_PATH, _request(4, 'tools/list', {})))
            refreshed_root_response = await _post(client, '/mcp', _request(5, 'tools/list', {}))
            allowed_response = await _post(client, '/mcp', _request(6, 'tools/call', {'name': 'get_filesystem_node', 'arguments': {'node_id': str(home.id)}}))
            assert allowed_response['result']['structuredContent']['id'] == str(home.id)
            service_factory.assert_called_once_with()
            forbidden_response = await _post(client, PUBLIC_PATH, _request(7, 'tools/call', {'name': 'get_filesystem_node', 'arguments': {'node_id': str(home.id)}}))
            forbidden_search = await _post(client, PUBLIC_PATH, _request(8, 'tools/call', {'name': 'filesystem_browse', 'arguments': {'operation': 'namespaces'}}))
    service_factory.assert_called_once_with()
    assert 'error' in forbidden_response or forbidden_response['result'].get('isError') is True
    assert 'error' in forbidden_search or forbidden_search['result'].get('isError') is True
    proxy_names = {tool['name'] for tool in proxy_response['result']['tools']}
    concurrent_proxy_names = {tool['name'] for tool in concurrent_proxy_response['result']['tools']}
    expected_root_names = {f'scope_test_{name}' for name in DOWNSTREAM_TOOL_NAMES} | {"report_diagnostic"} | FILESYSTEM_TOOL_NAMES
    if other_deferred:
        expected_root_names.remove("report_diagnostic")
        expected_root_names |= {"execute_tool", "search_tools"}
    root_names = {tool['name'] for tool in root_response['result']['tools']}
    refreshed_root_names = {tool['name'] for tool in refreshed_root_response['result']['tools']}
    assert proxy_names == set(DOWNSTREAM_TOOL_NAMES)
    assert concurrent_proxy_names == set(DOWNSTREAM_TOOL_NAMES)
    assert expected_root_names == root_names
    assert expected_root_names == refreshed_root_names
    assert "execute_code" not in refreshed_root_names

class RecordingClientSession:

    def __init__(self, session: Any, observed_states: list[tuple[str | None, str | None]]) -> None:
        self._session = session
        self._observed_states = observed_states

    async def call_tool(self, *args: object, **kwargs: Any) -> Any:
        result = await self._session.call_tool(*args, **kwargs)
        returned_state = result.request_state if isinstance(result, InputRequiredResult) else None
        request_state = kwargs.get('request_state')
        self._observed_states.append((request_state if isinstance(request_state, str) else None, returned_state))
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)

class RecordingFastMCPTransport(FastMCPTransport):

    def __init__(self, server: FastMCP) -> None:
        super().__init__(server)
        self.observed_states: list[tuple[str | None, str | None]] = []

    @asynccontextmanager
    async def connect_session(self, **kwargs: Any) -> AsyncIterator[RecordingClientSession]:
        async with super().connect_session(**kwargs) as session:
            yield RecordingClientSession(session, self.observed_states)

class ExecutionRecorder:

    def __init__(self) -> None:
        self.count = 0

    async def search_tools(self) -> dict[str, bool]:
        self.count += 1
        return {'executed': True}


async def _grant_search(context: PublicAppRuntimeContext, group: str) -> None:
    store = await create_group_permission_store(context.persistence_runtime.database)
    await store.update_group_permissions(permission_grants(
        group, (CONNECTOR_ID,), (ConnectorCapabilityRef(CONNECTOR_ID, "tool", "search_tools"),),
    ))
    context.group_permission_runtime_state.grant_connector(group, CONNECTOR_ID)
    context.group_permission_runtime_state.grant_tool(group, CONNECTOR_ID, 'search_tools')


class DownstreamApprovalHarness:

    def __init__(self, context: PublicAppRuntimeContext, mutation: CapabilityMutation, recorder: ExecutionRecorder) -> None:
        self.context = context
        self.mutation = mutation
        self.recorder = recorder

    @property
    def execution_count(self) -> int:
        return self.recorder.count

    async def reject(self) -> CallToolResult:

        async def reject_handler(*args: object) -> ElicitResult[dict[str, bool]]:
            return ElicitResult(action='decline')
        async with Client(self.context.mcp, elicitation_handler=reject_handler) as client:
            return await client.call_tool('scope_test_search_tools', {}, raise_on_error=False)

    async def accept(self) -> tuple[CallToolResult, list[tuple[str | None, str | None]]]:

        async def accept_handler(*args: object) -> dict[str, bool]:
            return {'value': True}
        transport = RecordingFastMCPTransport(self.context.mcp)
        async with Client(transport, elicitation_handler=accept_handler) as client:
            result = await client.call_tool('scope_test_search_tools', {}, raise_on_error=False)
        return (result, transport.observed_states)

    async def switch_to_direct(self) -> None:
        result = await self.mutation.apply_and_read(
            ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id=CONNECTOR_ID),
            (SetCapabilityInvocationPolicy(
                operation="set_capability_invocation_policy", capability_kind="tool",
                capability_key="search_tools", mode="direct", expected_revision=1,
            ),),
            policy_revisions("downstream_mcp", CONNECTOR_ID), publish_tool_events=True,
        )
        assert result == (("search_tools", 2),)

    async def call_direct(self) -> CallToolResult:
        async with Client(self.context.mcp) as client:
            return await client.call_tool('scope_test_search_tools', {})

@pytest_asyncio.fixture
async def downstream_approval_harness() -> AsyncIterator[DownstreamApprovalHarness]:
    persistence_runtime = await prepared_inmemory_runtime()
    await _persist_catalog(persistence_runtime.database)
    settings = MCPAppSettings(mcp=MCPSettings(downstream_discovery_enabled=False, _env_file=None), connector_store=ConnectorStoreConfig(type='inmemory'), connector_security={'configuration_secret': 'test-secret', 'approval_state_key': 'acceptance-approval-state-key-with-sufficient-entropy'}, _env_file=None)
    runtime = ConnectorRuntime(connector_registrations=[], connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(), connector_publishing_store=ConnectorPublishingStoreService(persistence_runtime.database, PUBLICATION_STATE_TABLE), connector_tool_mappings=[])
    database = persistence_runtime.database
    descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    mutation = CapabilityMutation(database, descriptions, ExposureDefaults())
    result = await mutation.apply_and_read(
        ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id=CONNECTOR_ID),
        (SetCapabilityInvocationPolicy(
            operation="set_capability_invocation_policy", capability_kind="tool",
            capability_key="search_tools", mode="ask", expected_revision=0,
        ),),
        policy_revisions("downstream_mcp", CONNECTOR_ID), publish_tool_events=True,
    )
    assert result == (("search_tools", 1),)
    recorder = ExecutionRecorder()
    downstream = FastMCP('approval-downstream')
    downstream.tool(name='search_tools')(recorder.search_tools)
    config = PublicAppConfig(settings=settings, telemetry=create_configured_mcp_telemetry(settings), connector_runtime=runtime, source_stores=ConnectorRuntimeSourceStores(), api_base_url=None, persistence_runtime=persistence_runtime)
    ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
    context = await create_runtime_context(config, downstream_client_factory=InMemoryServerClientFactory(downstream), ciphers=ciphers)
    harness = DownstreamApprovalHarness(context, mutation, recorder)
    await _grant_search(context, settings.mcp.test_user_group)
    token = auth_context_var.set(AuthenticatedUser(AccessToken(token=settings.mcp.test_bearer_token, client_id='acceptance-user', scopes=[], claims={'sub': 'acceptance-user', 'groups': [settings.mcp.test_user_group]})))
    yield harness
    auth_context_var.reset(token)

@pytest.mark.asyncio
async def test_persisted_ask_rejection_has_no_downstream_side_effects(downstream_approval_harness: DownstreamApprovalHarness) -> None:
    result = await downstream_approval_harness.reject()
    assert result.is_error is True
    assert downstream_approval_harness.execution_count == 0

@pytest.mark.asyncio
async def test_persisted_ask_sealed_fastmcp_continuation_echoes_state_and_executes_once(downstream_approval_harness: DownstreamApprovalHarness) -> None:
    (result, observed_states) = await downstream_approval_harness.accept()
    assert result.is_error is False
    assert result.structured_content == {'executed': True}
    assert downstream_approval_harness.execution_count == 1
    assert observed_states[0][0] is None
    sealed_state = observed_states[0][1]
    assert sealed_state is not None
    assert sealed_state.startswith('v1.')
    assert observed_states[1] == (sealed_state, None)

@pytest.mark.asyncio
async def test_persisted_ask_changed_to_direct_executes_once_without_elicitation(downstream_approval_harness: DownstreamApprovalHarness) -> None:
    await downstream_approval_harness.switch_to_direct()
    result = await downstream_approval_harness.call_direct()
    assert result.structured_content == {'executed': True}
    assert downstream_approval_harness.execution_count == 1


@pytest.mark.asyncio
async def test_separate_runtime_contexts_keep_injected_execution_factories_isolated() -> None:
    settings = MCPAppSettings(mcp=MCPSettings(metrics_enabled=False, downstream_discovery_enabled=False, _env_file=None), connector_store=ConnectorStoreConfig(type='inmemory'), connector_security={'configuration_secret': 'test-secret'}, _env_file=None)
    recorders = (ExecutionRecorder(), ExecutionRecorder())
    contexts: list[PublicAppRuntimeContext] = []
    try:
        for recorder in recorders:
            persistence = await prepared_inmemory_runtime()
            await _persist_catalog(persistence.database)
            runtime = ConnectorRuntime(connector_registrations=[], connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(), connector_publishing_store=ConnectorPublishingStoreService(persistence.database, PUBLICATION_STATE_TABLE), connector_tool_mappings=[])
            downstream = FastMCP('isolated-downstream')
            downstream.tool(name='search_tools')(recorder.search_tools)
            config = PublicAppConfig(settings=settings, telemetry=create_configured_mcp_telemetry(settings), connector_runtime=runtime, source_stores=ConnectorRuntimeSourceStores(), api_base_url=None, persistence_runtime=persistence)
            ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
            context = await create_runtime_context(config, downstream_client_factory=InMemoryServerClientFactory(downstream), ciphers=ciphers)
            contexts.append(context)
            await _grant_search(context, settings.mcp.test_user_group)
        token = auth_context_var.set(AuthenticatedUser(AccessToken(token=settings.mcp.test_bearer_token, client_id='isolation-user', scopes=[], claims={'sub': 'isolation-user', 'groups': [settings.mcp.test_user_group]})))
        try:
            for context, expected_counts in ((contexts[0], (1, 0)), (contexts[1], (1, 1)), (contexts[0], (2, 1))):
                async with Client(context.mcp) as client:
                    result = await client.call_tool('scope_test_search_tools', {})
                assert result.structured_content == {'executed': True}
                assert tuple(recorder.count for recorder in recorders) == expected_counts
        finally:
            auth_context_var.reset(token)
    finally:
        for context in contexts:
            await context.persistence_runtime.shutdown()
