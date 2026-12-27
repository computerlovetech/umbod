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

from live_runtime_tests.support.deletion import delete_group, workspace_client
from live_runtime_tests.support.echo import InstalledEcho, installed_echo
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.exposure import Exposure, visible_search_matches
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token
from live_runtime_tests.support.sdk import configuration_changes, prepare_configuration
from tests.support.connector_grant_http import patch_connector_grants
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


def _grant(api: httpx2.Client, echo: InstalledEcho, status: Literal["enabled", "disabled"]) -> None:
    patch_connector_grants(api, "admin", {"capabilities": [echo.grant(status)]})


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
        issued = checked(api.post(agents, json={"display_name": "Echo agent", "group_id": "admin", "expires_at": None}), 201)
        cleanup.callback(lambda: checked(api.delete(f"{agents}/{issued['metadata']['agent_id']}"), 204))
        async with mcp_client(url, user) as administrator, mcp_client(url, issued["token"]) as agent:
            await _deny_direct(agent, echo)
            _grant(api, echo, "enabled")
            cleanup.callback(_grant, api, echo, "disabled")
            await _wait_direct(agent, echo, visible=True)
            assert (await agent.call_tool(echo.tool, _ARGUMENTS)).structured_content == _EXPECTED
            assert echo.tool not in {tool.name for tool in await administrator.list_tools()}
            await _deny_direct(administrator, echo)
            _grant(api, echo, "disabled")
            await _deny_direct(agent, echo)
            await _wait_direct(agent, echo, visible=False)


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
                    _grant(api, echo, "disabled")
                    restore.callback(_grant, api, echo, "enabled")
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


def _expose(api: httpx2.Client, echo: InstalledEcho, mode: Exposure) -> None:
    url = f"{echo.path}/capabilities?include=exposure"
    current = checked(api.get(url))["exposure"]
    policy = {"mode": "direct", "groups": {} if mode == "direct" else {"admin": {"mode": mode}}}
    updated = checked(api.patch(url, json={"operations": [{
        "operation": "set_tool_exposure", "expected_revision": current["revision"], "policy": policy,
    }]}))["exposure"]
    assert updated == {"revision": current["revision"] + 1, "policy": policy}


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
            with ExitStack() as restore:
                _expose(api, echo, mode)
                restore.callback(_expose, api, echo, "direct")
                await _wait_direct(client, echo, visible=False)
                await _deny_direct(client, echo)
                await _check_gateway_access(client, other, echo, mode)
            await _wait_direct(client, echo, visible=True)
            assert (await client.call_tool(echo.tool, _ARGUMENTS)).structured_content == _EXPECTED
