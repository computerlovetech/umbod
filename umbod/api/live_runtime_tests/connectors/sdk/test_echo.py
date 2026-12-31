import asyncio
import os
import ssl
from collections.abc import Iterator
from contextlib import ExitStack
from typing import Any, Literal

import httpx2
import pytest
from fastmcp import Client
from mcp import types as mt
from pydantic import SecretStr

from live_runtime_tests.support.deletion import delete_group, workspace_client
from live_runtime_tests.support.echo import InstalledEcho, installed_echo
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.exposure import Exposure, change_exposure, visible_search_matches
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token
from live_runtime_tests.support.sdk import configuration_changes, prepare_configuration
from live_runtime_tests.support.user_grants import observed_user_id
from live_runtime_tests.support.group_target import GroupTarget, group_target
from umbod.mcp.connectors.sdk.code_names import sdk_code_function


_ARGUMENTS = {"message": "from another worker"}
_EXPECTED = {"result": {"instance_name": "Kind", **_ARGUMENTS}}


@pytest.fixture
def identity() -> Iterator[httpx2.Client]:
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as client:
        yield client


async def _wait_direct(client: Client[Any], echo: InstalledEcho, *, visible: bool) -> None:
    async with asyncio.timeout(15):
        while (echo.tool in {tool.name for tool in await client.list_tools()}) != visible:
            await asyncio.sleep(0.25)


async def _deny_direct(client: Client[Any], echo: InstalledEcho) -> None:
    denied = await client.call_tool(echo.tool, _ARGUMENTS, raise_on_error=False)
    assert denied.is_error and not denied.structured_content


def _grant(api: httpx2.Client, target: GroupTarget, echo: InstalledEcho, status: Literal["enabled", "disabled"]) -> None:
    target.patch_connectors(api, {"capabilities": [echo.grant(status)]})


def _enable_unmapped(api: httpx2.Client, echo: InstalledEcho, cleanup: ExitStack) -> None:
    form = checked(api.get(f"{echo.path}/configuration"))
    assert not form["configured"] and not form["published"]
    changes = {**configuration_changes(form), "configuration": {"instance_name": "Kind"}}
    prepare_configuration(api, form, changes).save(api)
    checked(api.post(f"{echo.path}/publish"))
    cleanup.callback(lambda: checked(api.post(f"{echo.path}/unpublish")))
    checked(api.patch(f"{echo.path}/capabilities?include=tools", json={"operations": [{
        "operation": "set_capability_activation", "capability_kind": "tool", "capability_key": "echo",
        "activation_status": "enabled",
    }]}))
    groups = "/api/admin/groups"
    if "admin" not in {row["group_id"] for row in checked(api.get(groups))["groups"]}:
        checked(api.post(groups, json={"group_id": "admin"}), 204)
        cleanup.callback(delete_group, api, "admin")


@pytest.mark.live_unmapped_identity
@pytest.mark.asyncio
async def test_unmapped_administrator_cannot_use_an_agents_exact_echo_grant(
    runtime_endpoints: RuntimeEndpoints, identity: httpx2.Client,
) -> None:
    url = os.environ["UMBOD_TEST_MCP_B_URL"]
    user = proxy_token(url, runtime_endpoints.bearer_token, identity)
    with workspace_client(runtime_endpoints) as api, ExitStack() as cleanup:
        echo = installed_echo(api)
        _enable_unmapped(api, echo, cleanup)
        agents = "/api/admin/tokens/agents"
        target = group_target(api, "admin")
        issued = checked(api.post(agents, json={
            "display_name": "Echo agent",
            "memberships": [target.membership],
            "expires_at": None,
        }), 201)
        cleanup.callback(lambda: checked(api.delete(f"{agents}/{issued['metadata']['agent_id']}"), 204))
        async with mcp_client(url, user) as administrator, mcp_client(url, issued["token"]) as agent:
            await _deny_direct(agent, echo)
            _grant(api, target, echo, "enabled")
            cleanup.callback(_grant, api, target, echo, "disabled")
            await _wait_direct(agent, echo, visible=True)
            assert (await agent.call_tool(echo.tool, _ARGUMENTS)).structured_content == _EXPECTED
            assert echo.tool not in {tool.name for tool in await administrator.list_tools()}
            await _deny_direct(administrator, echo)
            _grant(api, target, echo, "disabled")
            await _deny_direct(agent, echo)
            await _wait_direct(agent, echo, visible=False)
            agent_id = issued["metadata"]["agent_id"]
            path = f"/api/admin/permissions/targets/agent/{agent_id}/connector-grants"
            ref = {"connector_id": echo.permission_id, "capability_kind": "tool", "capability_key": "echo"}
            saved = checked(api.put(path, json={"expected_revision": 0, "direct": [ref]}))
            assert saved["target"] == {"kind": "agent", "target_id": agent_id}
            assert saved["direct"] == [ref] and saved["revision"] == 1
            assert (await agent.call_tool(echo.tool, _ARGUMENTS)).structured_content == _EXPECTED
            await _deny_direct(administrator, echo)
            cleared = checked(api.put(path, json={"expected_revision": 1, "direct": []}))
            assert cleared["direct"] == [] and cleared["revision"] == 2
            await _deny_direct(agent, echo)
            await _check_user_grant(api, administrator, agent, echo, ref)


async def _check_user_grant(
    api: httpx2.Client, administrator: Client[Any], agent: Client[Any], echo: InstalledEcho, ref: dict[str, str],
) -> None:
    user_id = await observed_user_id(api, api, "Kind Alice")
    path = f"/api/admin/permissions/targets/user/{user_id}/connector-grants"
    current = checked(api.get(path))
    assert not current["inherited"] and ref not in current["direct"]
    saved = checked(api.put(path, json={
        "expected_revision": current["revision"], "direct": [*current["direct"], ref],
    }))
    try:
        await _wait_direct(administrator, echo, visible=True)
        assert (await administrator.call_tool(echo.tool, _ARGUMENTS)).structured_content == _EXPECTED
        await _deny_direct(agent, echo)
    finally:
        checked(api.put(path, json={"expected_revision": saved["revision"], "direct": current["direct"]}))
    await _deny_direct(administrator, echo)
    await _wait_direct(administrator, echo, visible=False)


def _replace_agent_exposure(
    api: httpx2.Client, current: dict[str, Any], *, enabled: bool, overrides: list[dict[str, str]],
) -> dict[str, Any]:
    path = f"/api/admin/permissions/targets/agent/{current['target']['target_id']}/tool-exposure"
    saved = checked(api.put(path, json={
        "expected_etag": current["etag"], "enabled": enabled, "overrides": overrides,
    }))
    assert saved["enabled"] is enabled and saved["overrides"] == overrides
    assert saved["etag"] != current["etag"]
    return saved


def _assert_echo_route(snapshot: dict[str, Any], echo: InstalledEcho, mode: Exposure, source: str) -> None:
    provider, = snapshot["providers"]
    assert provider["provider_key"] == f"connector:{echo.permission_id}"
    assert provider["available"] and not provider["direct_only"] and provider["default_mode"] == "direct"
    assert provider["operations"] == [{
        "operation": "echo", "direct_grant": True, "groups": [], "mode": mode, "source": source,
    }]


async def _assert_agent_route(client: Client[Any], echo: InstalledEcho, route: Literal["direct", "deferred", "revoked"]) -> None:
    listed = {tool.name for tool in await client.list_tools()}
    expected = {"search_tools", "execute_tool"} if route == "deferred" else set()
    assert listed & {"search_tools", "execute_tool", "execute_code"} == expected
    assert (echo.tool in listed) == (route == "direct")
    arguments = {"tool_name": echo.tool, "arguments": _ARGUMENTS}
    if route == "direct":
        assert (await client.call_tool(echo.tool, _ARGUMENTS)).structured_content == _EXPECTED
    else:
        await _deny_direct(client, echo)
    if route == "deferred":
        match, = await visible_search_matches(client, query="echo", connector_ids=[echo.permission_id])
        assert match["tool_name"] == echo.tool and match["executors"] == ["execute_tool"]
        assert (await client.call_tool("execute_tool", arguments)).structured_content == _EXPECTED
    else:
        denied = await client.call_tool("execute_tool", arguments, raise_on_error=False)
        assert denied.is_error and not denied.structured_content


_EchoAgent = tuple[httpx2.Client, InstalledEcho, str, SecretStr]


@pytest.fixture
def echo_agent(runtime_endpoints: RuntimeEndpoints) -> Iterator[_EchoAgent]:
    with workspace_client(runtime_endpoints) as api, ExitStack() as cleanup:
        echo = installed_echo(api)
        agents = "/api/admin/tokens/agents"
        issued = checked(api.post(agents, json={
            "display_name": "Echo routing", "memberships": [], "expires_at": None,
        }), 201)
        agent_id = issued["metadata"]["agent_id"]
        credential_id = issued["metadata"]["credential_id"]
        cleanup.callback(lambda: checked(api.delete(f"{agents}/{agent_id}/credentials/{credential_id}"), 204))
        cleanup.callback(lambda: checked(api.delete(f"{agents}/{agent_id}"), 204))
        target = f"/api/admin/permissions/targets/agent/{agent_id}"
        ref = {"connector_id": echo.permission_id, "capability_kind": "tool", "capability_key": "echo"}
        granted = checked(api.put(f"{target}/connector-grants", json={"expected_revision": 0, "direct": [ref]}))
        assert granted["direct"] == [ref] and granted["revision"] == 1
        yield api, echo, agent_id, SecretStr(issued["token"])


def _stage_deferred(api: httpx2.Client, echo: InstalledEcho, agent_id: str) -> dict[str, Any]:
    path = f"/api/admin/permissions/targets/agent/{agent_id}/tool-exposure"
    initial = checked(api.get(path))
    assert initial["target"] == {"kind": "agent", "target_id": agent_id}
    assert initial["requires_opt_in"] and initial["can_edit"] and not initial["enabled"]
    assert initial["overrides"] == []
    _assert_echo_route(initial, echo, "direct", "default")
    choices = [{"provider_key": f"connector:{echo.permission_id}", "mode": "deferred"}]
    staged = _replace_agent_exposure(api, initial, enabled=False, overrides=choices)
    _assert_echo_route(staged, echo, "direct", "default")
    with httpx2.Client(
        base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], timeout=30,
        headers={"Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'},
    ) as replica:
        assert checked(replica.get(path)) == staged
    return staged


@pytest.mark.live_signed_identity
@pytest.mark.asyncio
async def test_agent_echo_exposure_follows_saved_opt_in_across_workers_without_rotating_token(
    runtime_endpoints: RuntimeEndpoints, identity: httpx2.Client, echo_agent: _EchoAgent,
) -> None:
    api, echo, agent_id, token = echo_agent
    url = os.environ["UMBOD_TEST_MCP_B_URL"]
    user = proxy_token(url, runtime_endpoints.bearer_token, identity)
    staged = _stage_deferred(api, echo, agent_id)
    async with (
        mcp_client(runtime_endpoints.mcp_url, token.get_secret_value()) as first,
        mcp_client(url, token.get_secret_value()) as second, mcp_client(url, user) as administrator,
    ):
        await asyncio.gather(*(_wait_direct(worker, echo, visible=True) for worker in (first, second)))
        await _assert_agent_route(first, echo, "direct")
        enabled = _replace_agent_exposure(api, staged, enabled=True, overrides=staged["overrides"])
        _assert_echo_route(enabled, echo, "deferred", "target")
        await asyncio.gather(*(_assert_agent_route(worker, echo, "deferred") for worker in (first, second)))
        assert echo.tool in {tool.name for tool in await administrator.list_tools()}
        assert (await administrator.call_tool(echo.tool, _ARGUMENTS)).structured_content == _EXPECTED
        disabled = _replace_agent_exposure(api, enabled, enabled=False, overrides=enabled["overrides"])
        _assert_echo_route(disabled, echo, "direct", "default")
        await _assert_agent_route(second, echo, "direct")
        reset = _replace_agent_exposure(api, disabled, enabled=True, overrides=[])
        _assert_echo_route(reset, echo, "direct", "default")
        await _assert_agent_route(first, echo, "direct")
        _replace_agent_exposure(api, reset, enabled=True, overrides=disabled["overrides"])
        await _assert_agent_route(second, echo, "deferred")
        grants = f"/api/admin/permissions/targets/agent/{agent_id}/connector-grants"
        checked(api.put(grants, json={"expected_revision": 1, "direct": []}))
        await asyncio.gather(*(_assert_agent_route(worker, echo, "revoked") for worker in (first, second)))


def _policy(api: httpx2.Client, echo: InstalledEcho, mode: Literal["ask", "direct"]) -> None:
    url = f"{echo.path}/capabilities?include=tools"
    current, = checked(api.get(url))["tools"]
    saved, = checked(api.patch(url, json={"operations": [{
        "operation": "set_capability_invocation_policy", "capability_kind": "tool", "capability_key": "echo",
        "mode": mode, "expected_revision": current["policy_revision"],
    }]}))["tools"]
    assert saved["invocation_mode"] == mode


@pytest.mark.live_signed_identity
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["grant", "publication"])
async def test_pending_echo_approval_cannot_survive_revocation_and_restoration(
    runtime_endpoints: RuntimeEndpoints, identity: httpx2.Client, change: str,
) -> None:
    url = os.environ["UMBOD_TEST_MCP_B_URL"]
    token = proxy_token(url, runtime_endpoints.bearer_token, identity)
    with workspace_client(runtime_endpoints) as api, ExitStack() as cleanup:
        echo = installed_echo(api)
        async with mcp_client(url, token) as client:
            await _wait_direct(client, echo, visible=True)
            _policy(api, echo, "ask")
            cleanup.callback(_policy, api, echo, "direct")
            pending = await client.session.call_tool(echo.tool, _ARGUMENTS, allow_input_required=True, read_timeout_seconds=30)
            assert isinstance(pending, mt.InputRequiredResult)
            with ExitStack() as restore:
                if change == "grant":
                    target = group_target(api, "admin")
                    _grant(api, target, echo, "disabled")
                    restore.callback(_grant, api, target, echo, "enabled")
                else:
                    checked(api.post(f"{echo.path}/unpublish"))
                    restore.callback(lambda: checked(api.post(f"{echo.path}/publish")))
                await _deny_direct(client, echo)
                await _wait_direct(client, echo, visible=False)
            await _wait_direct(client, echo, visible=True)
            stale = await client.session.call_tool(
                echo.tool, _ARGUMENTS, request_state=pending.request_state, read_timeout_seconds=30,
                input_responses={"connector_approval": mt.ElicitResult(action="accept", content={"value": True})},
            )
            assert isinstance(stale, mt.CallToolResult) and stale.is_error and not stale.structured_content


async def _check_gateway_access(
    client: Client[Any], other: Client[Any], echo: InstalledEcho, mode: Exposure,
) -> None:
    query = {"query": "echo", "connector_ids": [echo.permission_id]}
    async with asyncio.timeout(15):
        while not (matches := await visible_search_matches(client, **query)):
            await asyncio.sleep(0.25)
    match, = matches
    assert match["tool_name"] == echo.tool and match["connector_id"] == echo.permission_id
    assert await visible_search_matches(other, **query) == []
    if mode == "deferred":
        name = "execute_tool"
        arguments = {"tool_name": echo.tool, "arguments": _ARGUMENTS}
    else:
        name = "execute_code"
        binding = sdk_code_function(echo.identifier, "test", "echo")
        assert match["code_function_name"] == binding
        arguments = {"code": f"{binding}(message={_ARGUMENTS['message']!r})"}
    assert name in match["executors"]
    result = await client.call_tool(name, arguments)
    assert result.structured_content is not None
    assert (result.structured_content["final_value"] if mode == "code_mode" else result.structured_content) == _EXPECTED
    denied = await other.call_tool(name, arguments, raise_on_error=False)
    if mode == "code_mode" and not denied.is_error:
        assert denied.structured_content and denied.structured_content["outcome"] == "failure"
        assert all(call["outcome"] == "failure" for call in denied.structured_content["nested_calls"])
    else:
        assert denied.is_error and not denied.structured_content


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [
    pytest.param("deferred", marks=pytest.mark.live_deferred),
    pytest.param("code_mode", marks=pytest.mark.live_codemode),
])
async def test_echo_exposure_switches_without_leaking_to_ungranted_members(
    runtime_endpoints: RuntimeEndpoints, identity: httpx2.Client, mode: Exposure,
) -> None:
    url = os.environ["UMBOD_TEST_MCP_B_URL"]
    admin = proxy_token(url, runtime_endpoints.bearer_token, identity)
    member = proxy_token(url, os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"], identity)
    with workspace_client(runtime_endpoints) as api:
        echo = installed_echo(api)
        async with mcp_client(url, admin) as client, mcp_client(url, member) as other:
            await _wait_direct(client, echo, visible=True)
            assert (await client.call_tool(echo.tool, _ARGUMENTS)).structured_content == _EXPECTED
            assert echo.tool not in {tool.name for tool in await other.list_tools()}
            await _deny_direct(other, echo)
            target = group_target(api, "admin")
            await change_exposure(api, "sdk", str(echo.identifier), (target,), "direct", mode)
            try:
                await _wait_direct(client, echo, visible=False)
                await _deny_direct(client, echo)
                await _check_gateway_access(client, other, echo, mode)
            finally:
                await change_exposure(api, "sdk", str(echo.identifier), (target,), mode, "direct")
            await _wait_direct(client, echo, visible=True)
            assert (await client.call_tool(echo.tool, _ARGUMENTS)).structured_content == _EXPECTED
