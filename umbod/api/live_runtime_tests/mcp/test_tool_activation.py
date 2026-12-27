import asyncio
import json
from collections.abc import Iterator
from typing import Any, Literal
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from live_runtime_tests.support.echo import InstalledEcho, installed_echo
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.mcp import checked, mcp_client

pytestmark = pytest.mark.live_development


@pytest.fixture
def echo(runtime_endpoints: RuntimeEndpoints) -> Iterator[InstalledEcho]:
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, timeout=30) as api:
        connector = installed_echo(api)
        try:
            yield connector
        finally:
            _activate(runtime_endpoints, connector, "enabled")


@pytest.mark.asyncio
async def test_disabling_enabled_tool_removes_it_from_new_mcp_tools_list(
    runtime_endpoints: RuntimeEndpoints, echo: InstalledEcho,
) -> None:
    _activate(runtime_endpoints, echo, "disabled")
    await _wait_fresh(runtime_endpoints, echo, visible=False)

    _activate(runtime_endpoints, echo, "enabled")
    await _wait_fresh(runtime_endpoints, echo, visible=True)

    _activate(runtime_endpoints, echo, "disabled")
    await _wait_fresh(runtime_endpoints, echo, visible=False)


@pytest.mark.asyncio
async def test_disabling_enabled_tool_removes_it_from_existing_mcp_session_tools_list(
    runtime_endpoints: RuntimeEndpoints, echo: InstalledEcho,
) -> None:
    _activate(runtime_endpoints, echo, "disabled")
    await _wait_fresh(runtime_endpoints, echo, visible=False)

    transport = StreamableHttpTransport(
        runtime_endpoints.mcp_url, headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    )
    async with Client(transport, mode="legacy") as client:
        assert transport.get_session_id() is not None
        _activate(runtime_endpoints, echo, "enabled")
        async with asyncio.timeout(15):
            while echo.tool not in {tool.name for tool in await client.list_tools()}:
                await asyncio.sleep(0.25)
        arguments = {"message": "open session"}
        result = await client.call_tool(echo.tool, arguments)
        assert result.structured_content == {"result": {"instance_name": "Kind", **arguments}}

        _activate(runtime_endpoints, echo, "disabled")
        denied = await client.call_tool(echo.tool, arguments, raise_on_error=False)
        assert denied.is_error and not denied.structured_content
        async with asyncio.timeout(15):
            while echo.tool in {tool.name for tool in await client.list_tools()}:
                await asyncio.sleep(0.25)


@pytest.mark.asyncio
async def test_admin_mcp_write_changes_running_connector_tool_visibility(
    runtime_endpoints: RuntimeEndpoints, echo: InstalledEcho,
) -> None:
    _activate(runtime_endpoints, echo, "disabled")
    await _wait_fresh(runtime_endpoints, echo, visible=False)

    async with mcp_client(runtime_endpoints.admin_mcp_url, runtime_endpoints.bearer_token) as administrator:
        await _set_admin_activation(administrator, echo, "enabled")
        await _wait_fresh(runtime_endpoints, echo, visible=True)
        await _set_admin_activation(administrator, echo, "disabled")
        await _wait_fresh(runtime_endpoints, echo, visible=False)


@pytest.mark.asyncio
async def test_rest_and_mcp_share_internal_exposure_revisions(runtime_endpoints: RuntimeEndpoints) -> None:
    url = f"{runtime_endpoints.api_base_url}/api/admin/system-settings/internal-providers/agent-behaviour/exposure"
    current = _request_json("GET", url)["exposure"]
    transport = StreamableHttpTransport(
        runtime_endpoints.admin_mcp_url, headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"},
    )
    async with Client(transport) as administrator:
        inspect = {"request": {"operation": "read_internal_tool_exposure", "provider": "agent-behaviour"}}
        before = await administrator.call_tool("admin_inspect", inspect)
        assert before.structured_content["result"]["result"] == current
        policy = {"mode": "direct", "groups": {"admin": {"mode": "code_mode"}}}
        changed = await administrator.call_tool("admin_apply", {"request": {
            "operation": "update_internal_tool_exposure", "provider": "agent-behaviour",
            "expected_revision": current["revision"], "policy": policy,
        }})
        try:
            saved = _request_json("GET", url)["exposure"]
            assert saved == changed.structured_content["result"]["result"]
            assert saved == {"revision": current["revision"] + 1, "policy": policy}
        finally:
            restored = _request_json("PATCH", url, {
                "operation": "set_tool_exposure", "expected_revision": current["revision"] + 1,
                "policy": current["policy"],
            })
        after = await administrator.call_tool("admin_inspect", inspect)
        assert after.structured_content["result"]["result"] == restored["exposure"]


async def _set_admin_activation(
    administrator: Client[Any], echo: InstalledEcho, status: Literal["enabled", "disabled"]
) -> None:
    result = await administrator.call_tool(
        "admin_apply",
        {"request": {
            "operation": "update_connector_configuration",
            "connector": echo.reference,
            "desired_state": {
                "operations": [{
                    "operation": "set_capability_activation",
                    "capability_kind": "tool",
                    "capability_key": "echo",
                    "activation_status": status,
                }],
            },
        }},
    )
    operation_result = result.structured_content["result"]
    assert operation_result["operation"] == "update_connector_configuration"
    metadata = result.meta["computerlove.tech/umbod"]
    assert metadata["schema_version"] == 1
    assert metadata["guidance"]["outcome"] == "success"
    assert metadata["guidance"]["operation_state"] == "completed"
    assert metadata["guidance"]["recovery"]["retry"] == "not_needed"
    assert metadata["guidance"]["error"] is None
    assert any(
        capability["capability_key"] == "echo"
        and capability["activation_status"] == status
        for capability in operation_result["result"]["capabilities"]
    )


async def _wait_fresh(endpoints: RuntimeEndpoints, echo: InstalledEcho, *, visible: bool) -> None:
    async with asyncio.timeout(15):
        while True:
            async with mcp_client(endpoints.mcp_url, endpoints.bearer_token) as client:
                listed = {tool.name for tool in await client.list_tools()}
                if (echo.tool in listed) == visible:
                    return
            await asyncio.sleep(0.25)


def _activate(endpoints: RuntimeEndpoints, echo: InstalledEcho, status: Literal["enabled", "disabled"]) -> None:
    with httpx2.Client(base_url=endpoints.api_base_url, timeout=30) as api:
        response = checked(api.patch(f"{echo.path}/capabilities?include=tools", json={"operations": [{
            "operation": "set_capability_activation", "capability_kind": "tool", "capability_key": "echo",
            "activation_status": status,
        }]}))
        assert [(tool["name"], tool["activation_status"]) for tool in response["tools"]] == [("echo", status)]


def _request_json(method: str, url: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, method=method, headers=headers)
    try:
        with urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        payload_text = error.read().decode("utf-8")
        raise AssertionError(f"{method} {url} failed with {error.code}: {payload_text}") from error
