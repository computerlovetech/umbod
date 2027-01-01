import asyncio
from tests.support.connector_permissions import patch_group_permissions
from umbod.core.groups import GroupInstance
from umbod.core.invocation.policy import (
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyRecord,
    ConnectorInvocationPolicyUpdate,
)
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
)
from umbod.rest.factories import ConnectorApiDependencyFactories
from contextlib import AsyncExitStack
from collections.abc import Awaitable, Callable
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.mcp.connectors.sdk.read_routes import public_resource_uri
from typing import Any, Literal, Optional
from unittest.mock import Mock
import httpx2
import pytest
from tests.support.mcp_http import streaming_transport
from mcp.client.subscriptions import ToolsListChanged
from umbod.core.tool_exposure import Exposure, ProviderExposure, ProviderExposureMap
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from starlette.applications import Starlette
from starlette.types import Scope, Receive, Send
from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.core.callers import AuthenticationProvenance
from umbod.mcp.filesystem import CurrentFilesystemCallerCapture
from tests.umbod.mcp.filesystem.conftest import caller_snapshot
from tests.support.capability_operations import activate, invocation_policy
from tests.support.connector_grant_http import connector_grants_path
from umbod.core.activation import (
    create_capability_activation_store,
    ActivationStatus,
    CapabilityRef,
)
from umbod.mcp.context import PublicAppRuntimeContext
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings
from tests.umbod.mcp.integration.public_app_support import build_public_app

async def _admin_client(
    runtime_resources: AsyncExitStack, context: PublicAppRuntimeContext,
) -> httpx2.AsyncClient:
    factories = ConnectorApiDependencyFactories.from_settings(
        APISettings.model_validate(context.settings.model_dump()), context.persistence_runtime,
    )
    app = create_app_with_dependency_factories(factories)
    state = await runtime_resources.enter_async_context(app.router.lifespan_context(app))

    async def with_lifespan_state(scope: Scope, receive: Receive, send: Send) -> None:
        await app({**scope, "state": dict(state)}, receive, send)

    return await runtime_resources.enter_async_context(httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=with_lifespan_state), base_url="http://testserver",
    ))


async def _wait_for_echo_discovery(client: Client, name: str, *, visible: bool) -> set[str]:
    async with asyncio.timeout(5):
        while True:
            names = {tool.name for tool in await client.list_tools()}
            if (name in names) == visible:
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
    app, _token, _context, _echo, _ = await build_public_app(runtime_resources)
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
    _app, _token, context, _echo, _ = await build_public_app(runtime_resources)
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
    app, token, context, echo, _ = await build_public_app(runtime_resources, exposure_mode)
    caller = caller_snapshot(
        "alice", filesystem_managed_issuer(context.settings), (), AuthenticationProvenance.UPSTREAM_VERIFIED,
    )
    monkeypatch.setattr(CurrentFilesystemCallerCapture, "capture", Mock(return_value=caller))
    async with app.router.lifespan_context(app), Client(_http_transport(app, token)) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert ("filesystem_browse" in names) is (exposure_mode == "direct")
        assert (echo.route("echo_message") in names) is (exposure_mode == "direct")
        if exposure_mode == "direct":
            home = await client.call_tool("filesystem_browse", {"operation": "home"})
            assert not home.is_error
            echo_result = await client.call_tool(echo.route("echo_message"), {"message": "same session"})
            assert echo_result.structured_content == {"result": {"message": "same session"}}
        else:
            search = await client.call_tool("search_tools", {"query": "filesystem_browse"})
            match = next(item for item in search.structured_content["matches"] if item["tool_name"] == "filesystem_browse")
            assert match["executors"] == (["execute_tool"] if exposure_mode == "deferred" else ["execute_code"])


@pytest.mark.asyncio
async def test_granting_group_can_compose_filesystem_and_connector_without_direct_exposure(
    runtime_resources: AsyncExitStack, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def policies(identity: str) -> ProviderExposureMap:
        return {
            f"connector:{identity}": ProviderExposure(mode="direct", groups={"agents": Exposure(mode="code_mode")}),
            "internal:filesystem": ProviderExposure(groups={
                group: Exposure(mode="code_mode") for group in ("agents", "umbod-admins")
            }),
        }

    app, token, context, echo, _ = await build_public_app(runtime_resources, policies)
    caller = caller_snapshot(
        "alice", filesystem_managed_issuer(context.settings), ("agents",), AuthenticationProvenance.UPSTREAM_VERIFIED,
    )
    monkeypatch.setattr(CurrentFilesystemCallerCapture, "capture", Mock(return_value=caller))
    async with app.router.lifespan_context(app), Client(_http_transport(app, token)) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert {"search_tools", "execute_code"} <= names
        assert "execute_tool" not in names
        assert not {"filesystem_browse", echo.route("echo_message")} & names
        for name, arguments in (("filesystem_browse", {"operation": "home"}), (echo.route("echo_message"), {"message": "test"})):
            denied = await client.call_tool(name, arguments, raise_on_error=False)
            assert denied.is_error
        search = await client.call_tool("search_tools", {"query": "filesystem_browse"})
        match = next(item for item in search.structured_content["matches"] if item["tool_name"] == "filesystem_browse")
        assert match["executors"] == ["execute_code"]
        result = await client.call_tool("execute_code", {
            "code": f'home = filesystem_browse(operation="home")\n{echo.code("echo_message")}(message="ok")',
        })
        assert result.structured_content["outcome"] == "success", result.structured_content
        assert [call["tool_name"] for call in result.structured_content["nested_calls"]] == [
            "filesystem_browse", echo.route("echo_message"),
        ]


@pytest.mark.asyncio
async def test_modern_client_handles_sequential_requests_without_session_id(runtime_resources: AsyncExitStack) -> None:
    (app, token, _context, echo, _) = await build_public_app(runtime_resources)
    observed_session_ids: list[Optional[str]] = []

    async def record_session_id(request: httpx2.Request) -> None:
        observed_session_ids.append(request.headers.get('mcp-session-id'))
    transport = _http_transport(app, token, record_session_id)
    async with app.router.lifespan_context(app):
        async with Client(transport) as client:
            await client.list_tools()
            session_id = transport.get_session_id()
            result = await client.call_tool(echo.route("echo_message"), {'message': 'stateless'})
    assert session_id is None
    assert observed_session_ids
    assert set(observed_session_ids) == {None}
    assert result.is_error is False
    assert result.structured_content == {"result": {'message': 'stateless'}}

@pytest.mark.parametrize('exposure_mode', ['direct', 'deferred', 'codemode'])
@pytest.mark.asyncio
async def test_authenticated_agent_discovers_and_invokes_tool_in_exposure_mode(runtime_resources: AsyncExitStack, exposure_mode: Literal['direct', 'deferred', 'codemode']) -> None:
    (app, token, _context, echo, _) = await build_public_app(runtime_resources, exposure_mode)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            tool_names = set(tools)
            if exposure_mode == 'direct':
                result = await client.call_tool(echo.route("echo_message"), {'message': exposure_mode})
            elif exposure_mode == 'deferred':
                search = await client.call_tool('search_tools', {'query': 'echo message'})
                result = await client.call_tool('execute_tool', {'tool_name': echo.route("echo_message"), 'arguments': {'message': exposure_mode}})
            else:
                search = await client.call_tool('search_tools', {'query': 'echo message'})
                result = await client.call_tool('execute_code', {'code': f'{echo.code("echo_message")}(message="codemode")'})
    if exposure_mode == 'direct':
        assert echo.route("echo_message") in tool_names
        assert 'search_tools' not in tool_names
        assert tools[echo.route("echo_message")].input_schema['required'] == ['message']
        assert result.is_error is False
        assert result.structured_content == {"result": {'message': 'direct'}}
    else:
        assert echo.route("echo_message") not in tool_names
        assert 'search_tools' in tool_names
        assert search.structured_content['matches'][0]['tool_name'] == echo.route("echo_message")
        if exposure_mode == 'deferred':
            assert 'execute_tool' in tool_names
            assert result.structured_content == {"result": {'message': 'deferred'}}
        else:
            assert 'execute_code' in tool_names
            assert result.structured_content['outcome'] == 'success'
            assert result.structured_content['final_value'] == {"result": {'message': 'codemode'}}

@pytest.mark.asyncio
async def test_agent_receives_validation_error_for_missing_required_tool_argument(runtime_resources: AsyncExitStack) -> None:
    (app, token, _context, echo, _) = await build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            with pytest.raises(ToolError) as rejection:
                await client.call_tool(echo.route("echo_message"), {})
    assert str(rejection.value) == "invalid_arguments: Invalid tool arguments. Use arguments matching the tool input schema."

@pytest.mark.asyncio
async def test_agent_cannot_distinguish_unknown_tool_from_unauthorized_tool(runtime_resources: AsyncExitStack) -> None:
    app, token, context, echo, group = await build_public_app(runtime_resources)
    name = echo.route("echo_message")
    missing = echo.route("missing_message")
    arguments = {"message": "private-echo-payload"}
    private_values = (
        token, "agent@example.com", group.group_id, group.instance_id, echo.identity,
        str(echo.identifier), echo.identifier.hex, arguments["message"],
    )

    async def denial(client: Client, requested: str) -> str:
        with pytest.raises(ToolError) as rejection:
            await client.call_tool(requested, arguments)
        text = str(rejection.value)
        if not text.strip():
            pytest.fail("Tool denial was empty")
        normalized = text.replace(requested, "<tool>")
        if any(value.casefold() in normalized.casefold() for value in private_values):
            pytest.fail("Tool denial exposed private details")
        return normalized

    async with app.router.lifespan_context(app), Client(_http_transport(app, token)) as client:
        assert missing not in await _wait_for_echo_discovery(client, name, visible=True)
        result = await client.call_tool(name, arguments)
        if result.structured_content != {"result": arguments}:
            pytest.fail("Authorized echo did not return the supplied message")
        baseline = await denial(client, missing)

        await _revoke_echo_permission(context, group, echo.identity)
        await _wait_for_echo_discovery(client, name, visible=False)
        revoked_denial = await denial(client, name)
        missing_denial = await denial(client, missing)
        if not baseline == revoked_denial == missing_denial:
            pytest.fail("Tool denials differed from the pre-revocation missing-tool denial")

@pytest.mark.asyncio
async def test_admin_changes_routes_for_an_open_client(
    runtime_resources: AsyncExitStack,
) -> None:
    app, token, context, echo, _ = await build_public_app(runtime_resources)
    admin = await _admin_client(runtime_resources, context)
    catalogue = (await admin.get("/api/admin/groups")).raise_for_status().json()
    instance, = (row["instance_id"] for row in catalogue["groups"] if row["group_id"] == "agents")
    grants = connector_grants_path(instance)
    url = f"/api/admin/connectors/sdk/{echo.identifier}/capabilities?include=exposure"
    exposure = (await admin.get(url)).raise_for_status().json()["exposure"]
    assert exposure == {"revision": 0, "policy": {"mode": "direct", "groups": {}}}
    name = echo.route("echo_message")
    direct = {"message": "live"}
    deferred = {"tool_name": name, "arguments": direct}
    code = {"code": f'{echo.code("echo_message")}(message="live")'}
    transitions = (
        ("deferred", "execute_tool", deferred),
        ("code_mode", "execute_code", code),
        ("inherit", name, direct),
    )
    async with (
        streaming_transport(app, token) as transport,
        Client(transport) as client,
        client.listen(tools_list_changed=True) as changes,
    ):
        previous, arguments = name, direct
        assert name in {tool.name for tool in await client.list_tools()}
        for mode, active, payload in transitions:
            revision = exposure["revision"]
            response = await admin.patch(grants, json={
                "operation": "patch_connectors",
                "exposures": [{"connector_id": echo.identity, "expected_revision": revision, "mode": mode}],
            })
            assert response.status_code == 204, response.text
            assert response.content == b""
            exposure = (await admin.get(url)).raise_for_status().json()["exposure"]
            groups = {} if mode == "inherit" else {"agents": {"mode": mode}}
            assert exposure == {"revision": revision + 1, "policy": {"mode": "direct", "groups": groups}}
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
async def test_admin_activation_changes_public_tool_discovery_and_stale_invocation(runtime_resources: AsyncExitStack) -> None:
    app, token, context, echo, _ = await build_public_app(
        runtime_resources, tool_status=ActivationStatus.DISABLED,
    )
    admin = await _admin_client(runtime_resources, context)
    activation_path = f'/api/admin/connectors/sdk/{echo.identifier}/capabilities?include=tools'
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            assert echo.route("echo_message") not in {tool.name for tool in await client.list_tools()}
            enabled_response = await admin.patch(activation_path, json={"operations": [activate("tool", "echo_message", "enabled")]})
            assert enabled_response.status_code == 200, enabled_response.text
            names_when_enabled = await _wait_for_echo_discovery(client, echo.route("echo_message"), visible=True)
            disabled_response = await admin.patch(activation_path, json={"operations": [activate("tool", "echo_message", "disabled")]})
            names_when_disabled = await _wait_for_echo_discovery(client, echo.route("echo_message"), visible=False)
            with pytest.raises(ToolError) as rejection:
                await client.call_tool(echo.route("echo_message"), {'message': 'stale'})
    assert enabled_response.json()['tools'][0]['activation_status'] == 'enabled'
    assert echo.route("echo_message") in names_when_enabled
    assert disabled_response.status_code == 200
    assert disabled_response.json()['tools'][0]['activation_status'] == 'disabled'
    assert echo.route("echo_message") not in names_when_disabled
    assert str(rejection.value) == f"Authorization failed for tool '{echo.route('echo_message')}': not found or not authorized"

async def _revoke_echo_permission(context: PublicAppRuntimeContext, group: GroupInstance, identity: str) -> None:
    await patch_group_permissions(context.persistence_runtime.database, group, ConnectorPermissionPatch(
        connectors=(),
        capabilities=(CapabilityPermissionUpdate(
            ConnectorCapabilityRef(identity, 'tool', 'echo_message'), 'disabled',
        ),),
    ))


@pytest.mark.usefixtures('paused_event_delivery')
@pytest.mark.parametrize('change', ['activation', 'permission'])
@pytest.mark.parametrize("mode", ["direct", "deferred", "codemode"])
@pytest.mark.asyncio
async def test_stale_discovery_cannot_authorize_execution(
    runtime_resources: AsyncExitStack, change: str, mode: Literal['direct', 'deferred', 'codemode'],
) -> None:
    app, token, context, echo, group = await build_public_app(runtime_resources, mode)
    name = echo.route("echo_message")
    tool, arguments = {
        "direct": (name, {"message": "echo"}),
        "deferred": ("execute_tool", {"tool_name": name, "arguments": {"message": "echo"}}),
        "codemode": ("execute_code", {"code": f'{echo.code("echo_message")}(message="echo")'}),
    }[mode]
    async with app.router.lifespan_context(app), Client(_http_transport(app, token)) as client:
        before = await client.call_tool(tool, arguments)
        if mode == 'codemode':
            assert before.structured_content['outcome'] == 'success'
        else:
            assert before.structured_content == {"result": {'message': 'echo'}}
        if change == 'activation':
            activation = await create_capability_activation_store(context.persistence_runtime.database)
            await activation.set_status(
                CapabilityRef('sdk', echo.identity, 'tool', 'echo_message'), ActivationStatus.DISABLED,
            )
        else:
            await _revoke_echo_permission(context, group, echo.identity)
        if mode == 'direct':
            assert echo.route("echo_message") in {entry.name for entry in await client.list_tools()}
        else:
            search = await client.call_tool('search_tools', {'query': 'echo message'})
            assert echo.route("echo_message") in str(search.structured_content)
        result = await client.call_tool(tool, arguments, raise_on_error=False)
        if mode == 'codemode':
            assert result.structured_content['outcome'] == 'failure'
            assert result.structured_content['nested_calls'][0]['outcome'] == 'failure'
        else:
            assert result.is_error
            assert result.structured_content is None
            assert "sdk_unavailable: SDK tool is not available. Check access and configuration." in str(result.content)


async def _require_echo_approval(context: PublicAppRuntimeContext, identity: str) -> None:
    store = DatabaseConnectorInvocationPolicyStore(context.persistence_runtime.database)
    key = ConnectorInvocationPolicyKey('sdk', identity, 'echo_message')
    records = await store.compare_and_set_batch((ConnectorInvocationPolicyUpdate(key, 'ask', 0),))
    assert records == (ConnectorInvocationPolicyRecord(key, 'ask', 1),)


@pytest.mark.usefixtures('paused_event_delivery')
@pytest.mark.asyncio
async def test_permission_revoked_during_approval_blocks_execution(
    runtime_resources: AsyncExitStack,
) -> None:
    app, token, context, echo, group = await build_public_app(runtime_resources)
    await _require_echo_approval(context, echo.identity)
    approved = asyncio.Event()

    async def confirm(_message: str, *_args: object) -> dict[str, bool]:
        await _revoke_echo_permission(context, group, echo.identity)
        approved.set()
        return {'value': True}

    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token), elicitation_handler=confirm) as client:
            result = await client.call_tool(echo.route("echo_message"), {'message': 'stale'}, raise_on_error=False)
            assert approved.is_set()
            assert result.is_error
            assert result.structured_content is None
            assert result.meta is not None
            guidance = result.meta["computerlove.tech/umbod"]["guidance"]
            assert guidance["error"]["code"] == "sdk_unavailable"
            assert guidance["operation_state"] == "not_started"
            assert guidance["recovery"]["retry"] == "never"
            assert "sdk_unavailable: SDK tool is not available. Check access and configuration." in str(result.content)


@pytest.mark.parametrize('approved', [True, False], ids=['accepted', 'rejected'])
@pytest.mark.asyncio
async def test_admin_ask_policy_requires_agent_confirmation_before_http_invocation(runtime_resources: AsyncExitStack, approved: bool) -> None:
    (app, token, context, echo, _) = await build_public_app(runtime_resources)
    await _require_echo_approval(context, echo.identity)
    approval_requests: list[str] = []

    async def confirmation_handler(message: str, *_args: object) -> dict[str, bool]:
        approval_requests.append(message)
        return {'value': approved}
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token), elicitation_handler=confirmation_handler) as client:
            result = await client.call_tool(echo.route("echo_message"), {'message': 'requires approval'}, raise_on_error=False)
    assert len(approval_requests) == 1
    assert echo.route("echo_message") in approval_requests[0]
    assert result.is_error is not approved
    if approved:
        assert result.structured_content == {"result": {'message': 'requires approval'}}
    else:
        assert result.structured_content is None
        assert result.meta is not None
        guidance = result.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["error"]["code"] == "sdk_invocation_denied"
        assert guidance["operation_state"] == "not_started"
        assert guidance["recovery"]["retry"] == "never"

@pytest.mark.asyncio
async def test_admin_changes_observed_ask_policy_to_direct_without_further_elicitation(runtime_resources: AsyncExitStack) -> None:
    (app, token, context, echo, _) = await build_public_app(runtime_resources)
    admin = await _admin_client(runtime_resources, context)
    activation_path = f'/api/admin/connectors/sdk/{echo.identifier}/capabilities?include=tools'
    ask_response = await admin.patch(activation_path, json={"operations": [invocation_policy("echo_message", "ask", 0)]})
    assert ask_response.status_code == 200, ask_response.text
    ask_tool = ask_response.json()['tools'][0]
    assert ask_tool['invocation_mode'] == 'ask'
    assert ask_tool['policy_revision'] == 1
    approval_requests: list[str] = []

    async def confirmation_handler(message: str, *_args: object) -> dict[str, bool]:
        approval_requests.append(message)
        return {'value': True}
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token), elicitation_handler=confirmation_handler) as client:
            ask_result = await client.call_tool(echo.route("echo_message"), {'message': 'ask first'})
            assert ask_result.is_error is False
            assert ask_result.structured_content == {"result": {'message': 'ask first'}}
            assert len(approval_requests) == 1
            assert echo.route("echo_message") in approval_requests[0]
            direct_response = await admin.patch(activation_path, json={"operations": [invocation_policy("echo_message", "direct", 1)]})
            assert direct_response.status_code == 200, direct_response.text
            direct_tool = direct_response.json()['tools'][0]
            assert direct_tool['invocation_mode'] == 'direct'
            assert direct_tool['policy_revision'] == 2
            direct_result = await client.call_tool(echo.route("echo_message"), {'message': 'direct next'})
    assert len(approval_requests) == 1
    assert direct_result.is_error is False
    assert direct_result.structured_content == {"result": {'message': 'direct next'}}

@pytest.mark.usefixtures('paused_event_delivery')
@pytest.mark.parametrize('change', ['activation', 'permission'])
@pytest.mark.parametrize(('kind', 'key'), [
    ('prompt', 'repeat_message'), ('resource_template', 'echo://messages/{message}'),
])
@pytest.mark.asyncio
async def test_retained_managed_capabilities_recheck_access(
    runtime_resources: AsyncExitStack, change: str,
    kind: Literal['prompt', 'resource_template'], key: str,
) -> None:
    app, token, context, echo, group = await build_public_app(runtime_resources)
    async with app.router.lifespan_context(app), Client(_http_transport(app, token)) as client:
        if change == 'activation':
            activation = await create_capability_activation_store(context.persistence_runtime.database)
            await activation.set_status(
                CapabilityRef('sdk', echo.identity, kind, key), ActivationStatus.DISABLED,
            )
        else:
            await patch_group_permissions(context.persistence_runtime.database, group, ConnectorPermissionPatch(
                connectors=(),
                capabilities=(CapabilityPermissionUpdate(ConnectorCapabilityRef(echo.identity, kind, key), 'disabled'),),
            ))
        allowed = await client.call_tool(echo.route("echo_message"), {"message": "still allowed"})
        assert allowed.structured_content == {"result": {"message": "still allowed"}}
        if kind == 'prompt':
            assert echo.route("repeat_message") in {prompt.name for prompt in await client.list_prompts()}
            with pytest.raises(MCPError, match=r'^Managed prompt unavailable$'):
                await client.get_prompt(echo.route("repeat_message"), {'message': 'stale'})
        else:
            assert public_resource_uri(echo.identifier, key) in {entry.uri_template for entry in await client.list_resource_templates()}
            with pytest.raises(MCPError, match=r'^Managed resource unavailable$'):
                await client.read_resource(public_resource_uri(echo.identifier, 'echo://messages/stale'))


@pytest.mark.asyncio
async def test_authenticated_agent_discovers_and_uses_prompt_and_resource_over_http(runtime_resources: AsyncExitStack) -> None:
    (app, token, _context, echo, _) = await build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            prompts = {prompt.name: prompt for prompt in await client.list_prompts()}
            prompt = await client.get_prompt(echo.route("repeat_message"), {'message': 'hello'})
            templates = {template.uri_template: template for template in await client.list_resource_templates()}
            resources = await client.read_resource(public_resource_uri(echo.identifier, 'echo://messages/hello'))
    assert echo.route("repeat_message") in prompts
    assert prompts[echo.route("repeat_message")].arguments is not None
    assert prompts[echo.route("repeat_message")].arguments[0].name == 'message'
    assert prompt.messages[0].content.text == 'Repeat this message exactly: hello'
    assert public_resource_uri(echo.identifier, 'echo://messages/{message}') in templates
    assert templates[public_resource_uri(echo.identifier, 'echo://messages/{message}')].name == 'echo_message'
    assert resources[0].text == 'Echo resource: hello'

@pytest.mark.asyncio
async def test_agent_loses_discovery_and_execution_when_connector_is_unpublished(runtime_resources: AsyncExitStack) -> None:
    (app, token, context, echo, _) = await build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            names_before = {tool.name for tool in await client.list_tools()}
            publishing = await create_connector_publishing_store(context.persistence_runtime.database)
            await publishing.unpublish_connector(echo.identity)
            names_after = await _wait_for_echo_discovery(client, echo.route("echo_message"), visible=False)
            with pytest.raises(ToolError) as rejection:
                await client.call_tool(echo.route("echo_message"), {'message': 'stale'})
    assert echo.route("echo_message") in names_before
    assert echo.route("echo_message") not in names_after
    assert str(rejection.value) == f"Authorization failed for tool '{echo.route('echo_message')}': not found or not authorized"

@pytest.mark.asyncio
async def test_agent_loses_discovery_and_execution_when_permission_is_revoked(runtime_resources: AsyncExitStack) -> None:
    (app, token, context, echo, group) = await build_public_app(runtime_resources)
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            names_before = {tool.name for tool in await client.list_tools()}
            await _revoke_echo_permission(context, group, echo.identity)
            prompt = await client.get_prompt(echo.route("repeat_message"), {"message": "independent"})
            assert prompt.messages[0].content.text == "Repeat this message exactly: independent"
            names_after = await _wait_for_echo_discovery(client, echo.route("echo_message"), visible=False)
            with pytest.raises(ToolError) as rejection:
                await client.call_tool(echo.route("echo_message"), {'message': 'stale'})
    assert echo.route("echo_message") in names_before
    assert echo.route("echo_message") not in names_after
    assert str(rejection.value) == f"Authorization failed for tool '{echo.route('echo_message')}': not found or not authorized"
