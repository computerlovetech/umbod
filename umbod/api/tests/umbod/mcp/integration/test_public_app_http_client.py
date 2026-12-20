import asyncio
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    UpdateGroupPermissionsRequest,
)
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.rest.factories import ConnectorApiDependencyFactories
from contextlib import AsyncExitStack
from tests.persistence_runtime import create_inmemory_runtime
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal, Optional
from unittest.mock import Mock
import httpx2
import jwt
import pytest
from tests.support.mcp_http import streaming_transport
from mcp.client.subscriptions import ToolsListChanged
from tests.support.tool_exposure import seed_provider_exposure
from umbod.core.tool_exposure import Exposure, ProviderExposure, ProviderExposureMap
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from pydantic import ConfigDict, Field, SecretStr
from starlette.applications import Starlette
from umbod.config import InMemoryConnectorStoreConfig
from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.core.callers import AuthenticationProvenance
from umbod.mcp.filesystem import CurrentFilesystemCallerCapture
from tests.umbod.mcp.filesystem.conftest import caller_snapshot
from umbod.core.configuration import ConnectorConfigurationRegistry, ConnectorConfigurationService
from umbod.core.configuration.persistence.factories import create_encrypted_connector_configuration_store
from tests.support.capability_operations import activate, invocation_policy
from tests.support.connector_permissions import permission_grants
from umbod.core.connectors.native.deployment.availability import DeploymentConnectorAvailability
from umbod.core.connectors.native.runtime import assemble_connector_runtime
from umbod.core.activation import (
    ActivationStatus,
    CapabilityRef,
    create_capability_activation_store,
)
from umbod.mcp.context import PublicAppConfig, PublicAppRuntimeContext
from umbod.mcp.public_app import build_starlette_app_with_shared_persistence, create_runtime_context
from umbod.mcp.runtime_options import ConnectorRuntimeSourceStores
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings
from umbod_sdk.connectors.plugin_api import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.proxies import Model

class EchoConfiguration(Model):
    model_config = ConfigDict(extra='forbid')
    api_token: SecretStr = Field(description='Token used by the echo connector.')

def _echo_connector() -> Connector:
    connector = Connector(id='echo', name='Echo', description='Returns messages to MCP clients.', capability_description='Echo deterministic messages.', configuration=EchoConfiguration)

    @connector.configuration_check
    def check_configuration(configuration: EchoConfiguration) -> ConfigurationCheckResult:
        return ConfigurationCheckResult.valid()

    @connector.tool(description='Return a message to the caller.')
    def echo_message(message: str=Field(description='Message to return.'), configuration: Optional[EchoConfiguration]=None) -> dict[str, str]:
        return {'message': message}

    @connector.prompt(description='Create a prompt that asks an agent to repeat a message.')
    def repeat_message(message: str=Field(description='Message for the agent to repeat.'), configuration: Optional[EchoConfiguration]=None) -> str:
        return f'Repeat this message exactly: {message}'

    @connector.resource('echo://messages/{message}', name='echo_message', description='Read a deterministic echo message.')
    def read_message(message: str=Field(description='Message to read.'), configuration: Optional[EchoConfiguration]=None) -> str:
        return f'Echo resource: {message}'
    return connector

async def _build_public_app(runtime_resources: AsyncExitStack, exposure_mode: Literal['direct', 'deferred', 'codemode'] | ProviderExposureMap='direct', *, tool_status: ActivationStatus = ActivationStatus.ENABLED) -> tuple[Starlette, str, PublicAppRuntimeContext, ConnectorPublishingStoreService]:
    token = jwt.encode({'email': 'agent@example.com', 'groups': ['agents']}, key='', algorithm='none')
    mode = exposure_mode if isinstance(exposure_mode, str) else "direct"
    settings = MCPAppSettings(filesystem={'preview_max_bytes': 37}, rest={'metrics_enabled': False}, mcp=MCPSettings(tool_exposure_default_mode="code_mode" if mode == "codemode" else mode, metrics_enabled=False, auth_mode='single_test_user', test_bearer_token=token, downstream_discovery_enabled=False, _env_file=None), endpoints={'mcp_base_url': 'http://localhost'}, connector_store=InMemoryConnectorStoreConfig(), connector_security={'configuration_secret': 'test-secret', 'approval_state_key': 'integration-approval-state-key-with-sufficient-entropy'}, _env_file=None)
    persistence_runtime = create_inmemory_runtime()
    runtime_resources.push_async_callback(persistence_runtime.shutdown)
    await persistence_runtime.readiness.ensure_ready()
    if isinstance(exposure_mode, dict):
        await seed_provider_exposure(persistence_runtime.database, exposure_mode)
    ciphers = ConnectorCiphers.from_settings(settings.connector_security)
    configuration_store = ConnectorConfigurationService(
        registry=ConnectorConfigurationRegistry(schemas={'echo': EchoConfiguration}),
        store=await create_encrypted_connector_configuration_store(persistence_runtime.database),
        cipher=ciphers.configuration,
    )
    publishing_store = ConnectorPublishingStoreService(persistence_runtime.database, PUBLICATION_STATE_TABLE)
    await configuration_store.save_current_configuration('echo', EchoConfiguration(api_token=SecretStr('valid-token')))
    await publishing_store.publish_connector('echo')
    connector_runtime = assemble_connector_runtime(plugins=[_echo_connector()], availability=DeploymentConnectorAvailability.from_mapping({'connectors': [{'id': 'echo'}]}), configuration_store=configuration_store, publishing_store=publishing_store)
    activation_store = await create_capability_activation_store(persistence_runtime.database)
    await activation_store.set_status(CapabilityRef('native', 'echo', 'tool', 'echo_message'), tool_status)
    permission_store = await create_group_permission_store(persistence_runtime.database)
    await permission_store.update_group_permissions(permission_grants(group_id='agents', connector_ids=('echo',), capabilities=(ConnectorCapabilityRef('echo', 'tool', 'echo_message'), ConnectorCapabilityRef('echo', 'prompt', 'repeat_message'), ConnectorCapabilityRef('echo', 'resource_template', 'echo://messages/{message}'))))
    await activation_store.set_status(
        CapabilityRef('native', 'echo', 'prompt', 'repeat_message'),
        ActivationStatus.ENABLED,
    )
    await activation_store.set_status(
        CapabilityRef(
            'native', 'echo', 'resource_template', 'echo://messages/{message}'
        ),
        ActivationStatus.ENABLED,
    )
    config = PublicAppConfig(
        settings=settings,
        telemetry=create_configured_mcp_telemetry(settings),
        connector_runtime=connector_runtime,
        source_stores=ConnectorRuntimeSourceStores(),
        api_base_url=None,
        persistence_runtime=persistence_runtime,
    )
    context = await create_runtime_context(config, downstream_client_factory=await create_configured_downstream_client_factory(config.settings, config.persistence_runtime.database, ciphers=ciphers), ciphers=ciphers)
    return (await build_starlette_app_with_shared_persistence(context), token, context, publishing_store)


async def _admin_client(
    runtime_resources: AsyncExitStack, context: PublicAppRuntimeContext,
) -> httpx2.AsyncClient:
    factories = ConnectorApiDependencyFactories.from_settings(
        APISettings.model_validate(context.settings.model_dump()), context.persistence_runtime, [_echo_connector().registration()],
    )
    app = create_app_with_dependency_factories(factories)
    await runtime_resources.enter_async_context(app.router.lifespan_context(app))
    return await runtime_resources.enter_async_context(httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://testserver",
    ))


async def _wait_for_echo_discovery(client: Client, *, visible: bool) -> set[str]:
    async with asyncio.timeout(5):
        while True:
            names = {tool.name for tool in await client.list_tools()}
            if ('echo_echo_message' in names) == visible:
                return names
            await asyncio.sleep(0.05)


def _http_transport(app: Starlette, token: Optional[str], request_hook: Optional[Callable[[httpx2.Request], Awaitable[None]]]=None) -> StreamableHttpTransport:
    asgi_transport = httpx2.ASGITransport(app=app)

    def create_http_client(**kwargs: Any) -> httpx2.AsyncClient:
        event_hooks = {'request': [request_hook]} if request_hook is not None else None
        return httpx2.AsyncClient(transport=asgi_transport, event_hooks=event_hooks, **kwargs)
    headers = {'Authorization': f'Bearer {token}'} if token is not None else None
    return StreamableHttpTransport('http://localhost/mcp', headers=headers, httpx_client_factory=create_http_client)

@pytest.mark.asyncio
async def test_agent_without_valid_authentication_is_rejected_during_http_initialization(
    runtime_resources: AsyncExitStack, subtests: pytest.Subtests,
) -> None:
    app, _token, _context, _publishing_store = await _build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        for label, presented_token in (('missing', None), ('invalid', 'invalid-token')):
            with subtests.test(bearer=label):
                client = Client(_http_transport(app, presented_token))
                async with AsyncExitStack() as clients:
                    with pytest.raises(MCPError, match=r'^Server returned an error response$') as rejection:
                        await clients.enter_async_context(client)

                assert rejection.value.code == -32603
                assert rejection.value.message == 'Server returned an error response'

@pytest.mark.asyncio
async def test_public_application_wires_configured_filesystem_resource_limit(runtime_resources: AsyncExitStack) -> None:
    _app, _token, context, _publishing_store = await _build_public_app(runtime_resources)
    templates = await context.mcp.list_resource_templates(run_middleware=False)
    filesystem_template = next(template for template in templates if template.name == "filesystem_file")
    assert context.settings.filesystem.preview_max_bytes == 37
    assert filesystem_template.description == "Current authorized file content, complete reads up to 37 bytes."
    assert filesystem_template.to_mcp_template().mime_type is None


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure_mode", ["direct", "deferred", "codemode"])
async def test_public_http_session_exposes_filesystem_and_connector_tools(
    runtime_resources: AsyncExitStack, monkeypatch: pytest.MonkeyPatch,
    exposure_mode: Literal["direct", "deferred", "codemode"],
) -> None:
    app, token, context, _publishing_store = await _build_public_app(runtime_resources, exposure_mode)
    caller = caller_snapshot(
        "alice", filesystem_managed_issuer(context.settings), (), AuthenticationProvenance.UPSTREAM_VERIFIED,
    )
    monkeypatch.setattr(CurrentFilesystemCallerCapture, "capture", Mock(return_value=caller))
    async with app.router.lifespan_context(app), Client(_http_transport(app, token)) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert ("filesystem_browse" in names) is (exposure_mode == "direct")
        assert ("echo_echo_message" in names) is (exposure_mode == "direct")
        if exposure_mode == "direct":
            home = await client.call_tool("filesystem_browse", {"operation": "home"})
            assert not home.is_error
            echo = await client.call_tool("echo_echo_message", {"message": "same session"})
            assert echo.structured_content == {"message": "same session"}
        else:
            search = await client.call_tool("search_tools", {"query": "filesystem_browse"})
            match = next(item for item in search.structured_content["matches"] if item["tool_name"] == "filesystem_browse")
            assert match["executors"] == (["execute_tool"] if exposure_mode == "deferred" else ["execute_code"])


@pytest.mark.asyncio
async def test_granting_group_can_compose_filesystem_and_connector_without_direct_exposure(
    runtime_resources: AsyncExitStack, monkeypatch: pytest.MonkeyPatch,
) -> None:
    policies = {
        "connector:echo": ProviderExposure(mode="direct", groups={"agents": Exposure(mode="code_mode")}),
        "internal:filesystem": ProviderExposure(groups={
            group: Exposure(mode="code_mode") for group in ("agents", "umbod-admins")
        }),
    }
    app, token, context, _ = await _build_public_app(runtime_resources, policies)
    caller = caller_snapshot(
        "alice", filesystem_managed_issuer(context.settings), ("agents",), AuthenticationProvenance.UPSTREAM_VERIFIED,
    )
    monkeypatch.setattr(CurrentFilesystemCallerCapture, "capture", Mock(return_value=caller))
    async with app.router.lifespan_context(app), Client(_http_transport(app, token)) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert {"search_tools", "execute_code"} <= names
        assert "execute_tool" not in names
        assert not {"filesystem_browse", "echo_echo_message"} & names
        for name, arguments in (("filesystem_browse", {"operation": "home"}), ("echo_echo_message", {"message": "test"})):
            denied = await client.call_tool(name, arguments, raise_on_error=False)
            assert denied.is_error
        search = await client.call_tool("search_tools", {"query": "filesystem_browse"})
        match = next(item for item in search.structured_content["matches"] if item["tool_name"] == "filesystem_browse")
        assert match["executors"] == ["execute_code"]
        result = await client.call_tool("execute_code", {
            "code": 'home = filesystem_browse(operation="home")\necho_echo_message(message="ok")',
        })
        assert result.structured_content["outcome"] == "success", result.structured_content
        assert [call["tool_name"] for call in result.structured_content["nested_calls"]] == [
            "filesystem_browse", "echo_echo_message",
        ]


@pytest.mark.asyncio
async def test_modern_client_handles_sequential_requests_without_session_id(runtime_resources: AsyncExitStack) -> None:
    (app, token, _context, _publishing_store) = await _build_public_app(runtime_resources)
    observed_session_ids: list[Optional[str]] = []

    async def record_session_id(request: httpx2.Request) -> None:
        observed_session_ids.append(request.headers.get('mcp-session-id'))
    transport = _http_transport(app, token, record_session_id)
    async with app.router.lifespan_context(app):
        async with Client(transport) as client:
            await client.list_tools()
            session_id = transport.get_session_id()
            result = await client.call_tool('echo_echo_message', {'message': 'stateless'})
    assert session_id is None
    assert observed_session_ids
    assert set(observed_session_ids) == {None}
    assert result.is_error is False
    assert result.structured_content == {'message': 'stateless'}

@pytest.mark.parametrize('exposure_mode', ['direct', 'deferred', 'codemode'])
@pytest.mark.asyncio
async def test_authenticated_agent_discovers_and_invokes_tool_in_exposure_mode(runtime_resources: AsyncExitStack, exposure_mode: Literal['direct', 'deferred', 'codemode']) -> None:
    (app, token, _context, _publishing_store) = await _build_public_app(runtime_resources, exposure_mode)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            tool_names = set(tools)
            if exposure_mode == 'direct':
                result = await client.call_tool('echo_echo_message', {'message': exposure_mode})
            elif exposure_mode == 'deferred':
                search = await client.call_tool('search_tools', {'query': 'echo message'})
                result = await client.call_tool('execute_tool', {'tool_name': 'echo_echo_message', 'arguments': {'message': exposure_mode}})
            else:
                search = await client.call_tool('search_tools', {'query': 'echo message'})
                result = await client.call_tool('execute_code', {'code': 'echo_echo_message(message="codemode")'})
    if exposure_mode == 'direct':
        assert 'echo_echo_message' in tool_names
        assert 'search_tools' not in tool_names
        assert tools['echo_echo_message'].input_schema['required'] == ['message']
        assert result.is_error is False
        assert result.structured_content == {'message': 'direct'}
    else:
        assert 'echo_echo_message' not in tool_names
        assert 'search_tools' in tool_names
        assert search.structured_content['matches'][0]['tool_name'] == 'echo_echo_message'
        if exposure_mode == 'deferred':
            assert 'execute_tool' in tool_names
            assert result.structured_content == {'message': 'deferred'}
        else:
            assert 'execute_code' in tool_names
            assert result.structured_content['outcome'] == 'success'
            assert result.structured_content['final_value'] == {'message': 'codemode'}

@pytest.mark.asyncio
async def test_agent_receives_validation_error_for_missing_required_tool_argument(runtime_resources: AsyncExitStack) -> None:
    (app, token, _context, _publishing_store) = await _build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            with pytest.raises(ToolError) as rejection:
                await client.call_tool('echo_echo_message', {})
    assert 'message' in str(rejection.value)
    assert 'Missing required argument' in str(rejection.value)

@pytest.mark.asyncio
async def test_agent_cannot_distinguish_unknown_tool_from_unauthorized_tool(runtime_resources: AsyncExitStack) -> None:
    (app, token, _context, _publishing_store) = await _build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            with pytest.raises(ToolError) as rejection:
                await client.call_tool('unknown_tool', {})
    assert str(rejection.value) == "Authorization failed for tool 'unknown_tool': not found or not authorized"

@pytest.mark.asyncio
async def test_admin_changes_routes_for_an_open_client(
    runtime_resources: AsyncExitStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    availability = tmp_path / "availability.json"
    availability.write_text('{"connectors": [{"id": "echo"}]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability))
    app, token, context, _ = await _build_public_app(runtime_resources)
    admin = await _admin_client(runtime_resources, context)
    url = "/api/admin/connectors/native/echo/capabilities?include=exposure"
    name = "echo_echo_message"
    direct = {"message": "live"}
    deferred = {"tool_name": name, "arguments": direct}
    code = {"code": 'echo_echo_message(message="live")'}
    transitions = (
        ({"mode": "direct", "groups": {"agents": {"mode": "deferred"}}}, "execute_tool", deferred),
        ({"mode": "direct", "groups": {"agents": {"mode": "code_mode"}}}, "execute_code", code),
        ({"mode": "direct", "groups": {}}, name, direct),
    )
    async with (
        streaming_transport(app, token) as transport,
        Client(transport) as client,
        client.listen(tools_list_changed=True) as changes,
    ):
        previous, arguments = name, direct
        assert name in {tool.name for tool in await client.list_tools()}
        for revision, (policy, active, payload) in enumerate(transitions):
            response = await admin.patch(url, json={"operations": [{
                "operation": "set_tool_exposure", "expected_revision": revision, "policy": policy,
            }]})
            assert response.status_code == 200
            assert response.json()["exposure"] == {"revision": revision + 1, "policy": policy}
            async with asyncio.timeout(5):
                assert isinstance(await anext(changes), ToolsListChanged)
            names = {tool.name for tool in await client.list_tools()}
            assert active in names
            assert previous not in names
            assert ("search_tools" in names) == (active != name)
            with pytest.raises(ToolError):
                await client.call_tool(previous, arguments)
            result = await client.call_tool(active, payload)
            assert not result.is_error
            previous, arguments = active, payload


@pytest.mark.asyncio
async def test_admin_activation_changes_public_tool_discovery_and_stale_invocation(runtime_resources: AsyncExitStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    availability_path = tmp_path / 'connector-availability.json'
    availability_path.write_text('{"connectors": [{"id": "echo"}]}', encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(availability_path))
    app, token, context, _publishing_store = await _build_public_app(
        runtime_resources, tool_status=ActivationStatus.DISABLED,
    )
    admin = await _admin_client(runtime_resources, context)
    activation_path = '/api/admin/connectors/native/echo/capabilities?include=tools'
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            assert 'echo_echo_message' not in {tool.name for tool in await client.list_tools()}
            enabled_response = await admin.patch(activation_path, json={"operations": [activate("tool", "echo_message", "enabled")]})
            names_when_enabled = await _wait_for_echo_discovery(client, visible=True)
            disabled_response = await admin.patch(activation_path, json={"operations": [activate("tool", "echo_message", "disabled")]})
            names_when_disabled = await _wait_for_echo_discovery(client, visible=False)
            with pytest.raises(ToolError) as rejection:
                await client.call_tool('echo_echo_message', {'message': 'stale'})
    assert enabled_response.status_code == 200
    assert enabled_response.json()['tools'][0]['activation_status'] == 'enabled'
    assert 'echo_echo_message' in names_when_enabled
    assert disabled_response.status_code == 200
    assert disabled_response.json()['tools'][0]['activation_status'] == 'disabled'
    assert 'echo_echo_message' not in names_when_disabled
    assert str(rejection.value) == "Authorization failed for tool 'echo_echo_message': not found or not authorized"

async def _revoke_echo_permission(context: PublicAppRuntimeContext) -> None:
    permission_store = await create_group_permission_store(context.persistence_runtime.database)
    await permission_store.update_group_permissions(UpdateGroupPermissionsRequest(
        group_id='agents',
        connectors=(),
        capabilities=(CapabilityPermissionUpdate(
            ConnectorCapabilityRef('echo', 'tool', 'echo_message'), 'disabled',
        ),),
    ))


@pytest.mark.usefixtures('paused_event_delivery')
@pytest.mark.parametrize('change', ['activation', 'permission'])
@pytest.mark.parametrize(('mode', 'tool', 'arguments'), [
    ('direct', 'echo_echo_message', {'message': 'echo'}),
    ('deferred', 'execute_tool', {'tool_name': 'echo_echo_message', 'arguments': {'message': 'echo'}}),
    ('codemode', 'execute_code', {'code': 'echo_echo_message(message="echo")'}),
])
@pytest.mark.asyncio
async def test_stale_discovery_cannot_authorize_execution(
    runtime_resources: AsyncExitStack, change: str, mode: Literal['direct', 'deferred', 'codemode'],
    tool: str, arguments: dict[str, object],
) -> None:
    app, token, context, _publishing_store = await _build_public_app(runtime_resources, mode)
    async with app.router.lifespan_context(app), Client(_http_transport(app, token)) as client:
        before = await client.call_tool(tool, arguments)
        if mode == 'codemode':
            assert before.structured_content['outcome'] == 'success'
        else:
            assert before.structured_content == {'message': 'echo'}
        if change == 'activation':
            await context.mcp.capability_activation_store.set_status(
                CapabilityRef('native', 'echo', 'tool', 'echo_message'), ActivationStatus.DISABLED,
            )
        else:
            await _revoke_echo_permission(context)
        if mode == 'direct':
            assert 'echo_echo_message' in {entry.name for entry in await client.list_tools()}
        else:
            search = await client.call_tool('search_tools', {'query': 'echo message'})
            assert 'echo_echo_message' in str(search.structured_content)
        result = await client.call_tool(tool, arguments, raise_on_error=False)
        if mode == 'codemode':
            assert result.structured_content['outcome'] == 'failure'
            assert result.structured_content['nested_calls'][0]['outcome'] == 'failure'
        else:
            assert result.is_error
            assert 'Connector invocation denied' in str(result.content)


@pytest.mark.usefixtures('paused_event_delivery')
@pytest.mark.asyncio
async def test_permission_revoked_during_approval_blocks_execution(
    runtime_resources: AsyncExitStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    availability_path = tmp_path / 'connector-availability.json'
    availability_path.write_text('{"connectors": [{"id": "echo"}]}', encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(availability_path))
    app, token, context, _publishing_store = await _build_public_app(runtime_resources)
    admin = await _admin_client(runtime_resources, context)
    response = await admin.patch('/api/admin/connectors/native/echo/capabilities?include=tools', json={
        "operations": [invocation_policy("echo_message", "ask", 0)],
    })
    assert response.status_code == 200
    approved = asyncio.Event()

    async def confirm(_message: str, *_args: object) -> dict[str, bool]:
        await _revoke_echo_permission(context)
        approved.set()
        return {'value': True}

    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token), elicitation_handler=confirm) as client:
            result = await client.call_tool('echo_echo_message', {'message': 'stale'}, raise_on_error=False)
            assert approved.is_set()
            assert result.is_error
            assert 'Connector invocation denied' in str(result.content)


@pytest.mark.parametrize('approved', [True, False], ids=['accepted', 'rejected'])
@pytest.mark.asyncio
async def test_admin_ask_policy_requires_agent_confirmation_before_http_invocation(runtime_resources: AsyncExitStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approved: bool) -> None:
    availability_path = tmp_path / 'connector-availability.json'
    availability_path.write_text('{"connectors": [{"id": "echo"}]}', encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(availability_path))
    (app, token, context, _publishing_store) = await _build_public_app(runtime_resources)
    admin = await _admin_client(runtime_resources, context)
    policy_response = await admin.patch('/api/admin/connectors/native/echo/capabilities?include=tools', json={"operations": [invocation_policy("echo_message", "ask", 0)]})
    approval_requests: list[str] = []

    async def confirmation_handler(message: str, *_args: object) -> dict[str, bool]:
        approval_requests.append(message)
        return {'value': approved}
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token), elicitation_handler=confirmation_handler) as client:
            result = await client.call_tool('echo_echo_message', {'message': 'requires approval'}, raise_on_error=False)
    assert policy_response.status_code == 200
    assert policy_response.json()['tools'][0]['invocation_mode'] == 'ask'
    assert len(approval_requests) == 1
    assert 'echo_echo_message' in approval_requests[0]
    assert result.is_error is not approved
    if approved:
        assert result.structured_content == {'message': 'requires approval'}

@pytest.mark.asyncio
async def test_admin_changes_observed_ask_policy_to_direct_without_further_elicitation(runtime_resources: AsyncExitStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    availability_path = tmp_path / 'connector-availability.json'
    availability_path.write_text('{"connectors": [{"id": "echo"}]}', encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(availability_path))
    (app, token, context, _publishing_store) = await _build_public_app(runtime_resources)
    admin = await _admin_client(runtime_resources, context)
    activation_path = '/api/admin/connectors/native/echo/capabilities?include=tools'
    ask_response = await admin.patch(activation_path, json={"operations": [invocation_policy("echo_message", "ask", 0)]})
    approval_requests: list[str] = []

    async def confirmation_handler(message: str, *_args: object) -> dict[str, bool]:
        approval_requests.append(message)
        return {'value': True}
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token), elicitation_handler=confirmation_handler) as client:
            ask_result = await client.call_tool('echo_echo_message', {'message': 'ask first'})
            direct_response = await admin.patch(activation_path, json={"operations": [invocation_policy("echo_message", "direct", 1)]})
            direct_result = await client.call_tool('echo_echo_message', {'message': 'direct next'})
    assert ask_response.status_code == 200
    assert ask_response.json()['tools'][0]['policy_revision'] == 1
    assert ask_result.structured_content == {'message': 'ask first'}
    assert len(approval_requests) == 1
    assert direct_response.status_code == 200
    assert direct_response.json()['tools'][0]['invocation_mode'] == 'direct'
    assert direct_response.json()['tools'][0]['policy_revision'] == 2
    assert direct_result.is_error is False
    assert direct_result.structured_content == {'message': 'direct next'}

@pytest.mark.usefixtures('paused_event_delivery')
@pytest.mark.parametrize('change', ['activation', 'permission'])
@pytest.mark.parametrize(('kind', 'key'), [
    ('prompt', 'repeat_message'), ('resource_template', 'echo://messages/{message}'),
])
@pytest.mark.asyncio
async def test_retained_native_capabilities_recheck_access(
    runtime_resources: AsyncExitStack, change: str,
    kind: Literal['prompt', 'resource_template'], key: str,
) -> None:
    app, token, context, _publishing_store = await _build_public_app(runtime_resources)
    async with app.router.lifespan_context(app), Client(_http_transport(app, token)) as client:
        if change == 'activation':
            await context.mcp.capability_activation_store.set_status(
                CapabilityRef('native', 'echo', kind, key), ActivationStatus.DISABLED,
            )
        else:
            store = await create_group_permission_store(context.persistence_runtime.database)
            await store.update_group_permissions(UpdateGroupPermissionsRequest(
                group_id='agents', connectors=(),
                capabilities=(CapabilityPermissionUpdate(ConnectorCapabilityRef('echo', kind, key), 'disabled'),),
            ))
        if kind == 'prompt':
            assert 'echo_repeat_message' in {prompt.name for prompt in await client.list_prompts()}
            with pytest.raises(MCPError, match='Connector invocation denied'):
                await client.get_prompt('echo_repeat_message', {'message': 'stale'})
        else:
            assert key in {entry.uri_template for entry in await client.list_resource_templates()}
            with pytest.raises(MCPError, match='Connector invocation denied'):
                await client.read_resource('echo://messages/stale')


@pytest.mark.asyncio
async def test_authenticated_agent_discovers_and_uses_prompt_and_resource_over_http(runtime_resources: AsyncExitStack) -> None:
    (app, token, _context, _publishing_store) = await _build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            prompts = {prompt.name: prompt for prompt in await client.list_prompts()}
            prompt = await client.get_prompt('echo_repeat_message', {'message': 'hello'})
            templates = {template.uri_template: template for template in await client.list_resource_templates()}
            resources = await client.read_resource('echo://messages/hello')
    assert 'echo_repeat_message' in prompts
    assert prompts['echo_repeat_message'].arguments is not None
    assert prompts['echo_repeat_message'].arguments[0].name == 'message'
    assert prompt.messages[0].content.text == 'Repeat this message exactly: hello'
    assert 'echo://messages/{message}' in templates
    assert templates['echo://messages/{message}'].name == 'echo_message'
    assert resources[0].text == 'Echo resource: hello'

@pytest.mark.asyncio
async def test_agent_loses_discovery_and_execution_when_connector_is_unpublished(runtime_resources: AsyncExitStack) -> None:
    (app, token, _context, publishing_store) = await _build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            names_before = {tool.name for tool in await client.list_tools()}
            await publishing_store.unpublish_connector('echo')
            names_after = await _wait_for_echo_discovery(client, visible=False)
            with pytest.raises(ToolError) as rejection:
                await client.call_tool('echo_echo_message', {'message': 'stale'})
    assert 'echo_echo_message' in names_before
    assert 'echo_echo_message' not in names_after
    assert str(rejection.value) == "Authorization failed for tool 'echo_echo_message': not found or not authorized"

@pytest.mark.asyncio
async def test_agent_loses_discovery_and_execution_when_permission_is_revoked(runtime_resources: AsyncExitStack) -> None:
    (app, token, context, _publishing_store) = await _build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            names_before = {tool.name for tool in await client.list_tools()}
            await _revoke_echo_permission(context)
            names_after = await _wait_for_echo_discovery(client, visible=False)
            with pytest.raises(ToolError) as rejection:
                await client.call_tool('echo_echo_message', {'message': 'stale'})
    assert 'echo_echo_message' in names_before
    assert 'echo_echo_message' not in names_after
    assert str(rejection.value) == "Authorization failed for tool 'echo_echo_message': insufficient permissions"
