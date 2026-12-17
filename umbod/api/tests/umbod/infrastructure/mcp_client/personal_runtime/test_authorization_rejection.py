import asyncio

import pytest

from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalAuthorizationRejected, PersonalAuthorizationRejectedBeforeDispatch, PersonalRuntimeLimits, PersonalRuntimeTarget, PersonalRuntimeUnavailable, PersonalToolCall

from .conftest import ScriptedNetwork, ScriptedResolver, make_transport
from .contracts import LOOKUP_FINGERPRINT


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 500])
async def test_only_actual_resource_401_becomes_sanitized_typed_rejection(target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork, status: int) -> None:
    network.status = status
    network.response_headers = {"content-type": "invalid/header-sentinel", "www-authenticate": 'Bearer realm="header-sentinel", error="invalid_token"', "location": "https://evil.example/body-sentinel"}
    network.call_result = {"secret": "body-sentinel"}
    transport = make_transport(limits, network, ScriptedResolver())
    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await transport.list_tools(target)
    assert type(caught.value) is (PersonalAuthorizationRejectedBeforeDispatch if status == 401 else PersonalRuntimeUnavailable)
    assert caught.value.__context__ is None
    assert str(caught.value) == "Personal MCP unavailable"
    assert len(network.requests) == 1


@pytest.mark.asyncio
async def test_explicit_discovery_rejection_is_safe_to_retry(target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork) -> None:
    network.response_headers["www-authenticate"] = 'Bearer error="invalid_token"'
    network.rpc_status["tools/list"] = 401
    transport = make_transport(limits, network, ScriptedResolver())
    with pytest.raises(PersonalAuthorizationRejectedBeforeDispatch):
        await transport.list_tools(target)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,status,expected",
    [
        ("tools/list", 401, PersonalAuthorizationRejectedBeforeDispatch),
        ("tools/call", 401, PersonalAuthorizationRejected),
        ("tools/call", 403, PersonalRuntimeUnavailable),
        ("tools/call", 500, PersonalRuntimeUnavailable),
    ],
)
async def test_only_preflight_rejection_is_safe_to_replay(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork,
    method: str, status: int, expected: type[PersonalRuntimeUnavailable],
) -> None:
    network.response_headers["www-authenticate"] = 'Bearer error="invalid_token"'
    network.rpc_status[method] = status
    transport = make_transport(limits, network, ScriptedResolver())
    command = PersonalToolCall(target=target, tool_name="lookup", expected_fingerprint=LOOKUP_FINGERPRINT, arguments={})
    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await transport.call_tool(command)
    assert type(caught.value) is expected
    assert sum(body.get("method") == "tools/call" for _, _, body in network.requests) == int(method == "tools/call")


@pytest.mark.asyncio
@pytest.mark.parametrize("challenge", [
    "", 'Basic error="invalid_token"', 'Bearer error="insufficient_scope"', 'Bearer realm="invalid_token"',
    'Bearer error="invalid_token", error="insufficient_scope"', 'Bearer realm="a", Basic error="invalid_token"',
])
async def test_unauthorized_without_definitive_invalid_token_does_not_trigger_renewal(
    target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork, challenge: str,
) -> None:
    network.status = 401
    network.response_headers["www-authenticate"] = challenge
    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await make_transport(limits, network, ScriptedResolver()).list_tools(target)
    assert type(caught.value) is PersonalRuntimeUnavailable
    assert caught.value.diagnostic.reason == "http_rejected"


@pytest.mark.asyncio
async def test_reflected_token_on_401_never_crosses_the_network_guard(target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork) -> None:
    network.status = 401
    network.response_headers = {"content-type": "alice-secret-token", "www-authenticate": "alice-secret-token"}
    transport = make_transport(limits, network, ScriptedResolver())
    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await transport.list_tools(target)
    assert str(caught.value) == "Personal MCP unavailable"
    assert caught.value.__context__ is None


@pytest.mark.asyncio
async def test_cleanup_401_does_not_create_rejection(target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork) -> None:
    network.session = True
    network.response_headers["www-authenticate"] = 'Bearer error="invalid_token"'
    network.cleanup_status = 401
    transport = make_transport(limits, network, ScriptedResolver())
    try:
        await transport.list_tools(target)
    except PersonalRuntimeUnavailable as error:
        assert not isinstance(error, PersonalAuthorizationRejected)
    assert any(request[0] == "DELETE" for request in network.requests)


@pytest.mark.asyncio
async def test_external_cancellation_is_not_rejection(target: PersonalRuntimeTarget, limits: PersonalRuntimeLimits, network: ScriptedNetwork) -> None:
    network.delay = 30
    transport = make_transport(limits, network, ScriptedResolver())
    task = asyncio.create_task(transport.list_tools(target))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
