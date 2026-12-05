import asyncio
import json
import os
import ssl
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import httpx
import jwt
import pytest
from fastmcp import Client

from conftest import RuntimeEndpoints
from test_running_personal_mcp_execution import checked, mcp_client, proxy_token

pytestmark = pytest.mark.skipif(
    os.environ.get("UMBOD_TEST_FILESYSTEM_ENABLED", "true") != "false",
    reason="Requires a runtime deployed with the filesystem off",
)

CONNECTOR = "/api/admin/connectors/catalog/test"
CONNECTOR_TOOL = "test_echo"
FILESYSTEM_RESOURCE_PREFIX = "umbod://filesystem"
FILESYSTEM_TOOLS = frozenset({
    "filesystem_browse", "filesystem_upload", "filesystem_begin_upload", "filesystem_complete_upload",
    "filesystem_replace_content", "filesystem_delete_file", "filesystem_share",
    "filesystem_search_sharing_recipients", "create_filesystem_file", "create_filesystem_directory",
    "get_filesystem_node", "list_filesystem_children", "update_filesystem_node",
})
NODE = "00000000-0000-0000-0000-000000000000"
FILESYSTEM_REQUESTS = (
    ("GET", "/api/me/filesystem/namespaces"),
    ("GET", "/api/me/filesystem/browse"),
    ("POST", "/api/me/filesystem/home"),
    ("GET", "/api/me/filesystem/shared-with-me"),
    ("GET", "/api/me/filesystem/nodes/" + NODE),
    ("GET", "/api/me/filesystem/nodes/" + NODE + "/access"),
    ("GET", "/api/admin/filesystem/namespaces"),
    ("POST", "/api/admin/filesystem/namespaces"),
    ("PUT", "/api/filesystem/uploads/" + NODE + "/transfer"),
)


@dataclass(frozen=True)
class DisabledRuntime:
    apis: tuple[httpx.Client, ...]
    mcp_urls: tuple[str, ...]
    bearer_token: str
    identity: httpx.Client


@pytest.fixture
def disabled_runtime(runtime_endpoints: RuntimeEndpoints) -> Iterator[DisabledRuntime]:
    bearer = runtime_endpoints.bearer_token
    assert jwt.get_unverified_header(bearer).get("alg") == "RS256", "Run in the runner's verified-user stage"
    headers = {"Authorization": "Bearer " + bearer}
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with (
        httpx.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=30) as api,
        httpx.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as second_api,
        httpx.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30, follow_redirects=False) as identity,
    ):
        yield DisabledRuntime(
            apis=(api, second_api),
            mcp_urls=(runtime_endpoints.mcp_url, os.environ["UMBOD_TEST_MCP_B_URL"]),
            bearer_token=bearer,
            identity=identity,
        )


async def wait_for_tool(client: Client[Any], name: str) -> set[str]:
    deadline = asyncio.get_running_loop().time() + 15
    while True:
        names = {tool.name for tool in await client.list_tools()}
        if name in names:
            return names
        assert asyncio.get_running_loop().time() < deadline, f"Connector tool did not become available: {name}"
        await asyncio.sleep(0.25)


def test_file_api_is_absent_on_every_worker_for_a_verified_administrator(disabled_runtime: DisabledRuntime) -> None:
    for api in disabled_runtime.apis:
        profile = api.get("/api/me/profile")
        assert profile.status_code == 200, profile.text
        assert api.get("/api/admin/groups").status_code == 200
        for method, path in FILESYSTEM_REQUESTS:
            response = api.request(method, path)
            assert response.status_code == 404, f"{method} {path} returned {response.status_code}"
        contract = api.get("/api/admin/openapi.json")
        assert contract.status_code == 200
        assert not [path for path in contract.json()["paths"] if "filesystem" in path]


@pytest.mark.asyncio
async def test_mcp_offers_no_filesystem_surface_while_connector_tools_execute(disabled_runtime: DisabledRuntime) -> None:
    runtime = disabled_runtime
    administrator = runtime.apis[0]
    checked(administrator.put(CONNECTOR + "/tools/activation", json={
        "tools": [{"tool_id": "echo", "activation_status": "enabled"}],
    }))
    checked(administrator.put("/api/admin/permissions/groups/admin/permissions", json={"capabilities": [{
        "connector_id": "test", "capability_kind": "tool", "capability_key": "echo", "permission_status": "enabled",
    }]}))
    for url in runtime.mcp_urls:
        token = proxy_token(url, runtime.bearer_token, runtime.identity)
        async with mcp_client(url, token) as client:
            names = await wait_for_tool(client, CONNECTOR_TOOL)
            assert not names & FILESYSTEM_TOOLS
            assert not [name for name in names if "filesystem" in name]
            assert not [item for item in await client.list_resources() if str(item.uri).startswith(FILESYSTEM_RESOURCE_PREFIX)]
            templates = await client.list_resource_templates()
            assert not [item for item in templates if item.uriTemplate.startswith(FILESYSTEM_RESOURCE_PREFIX)]

            unknown = "umbod_absent_" + uuid4().hex
            missing = await client.call_tool(unknown, {}, raise_on_error=False)
            assert missing.is_error is True
            for tool_name in sorted(FILESYSTEM_TOOLS):
                absent = await client.call_tool(tool_name, {"operation": "namespaces"}, raise_on_error=False)
                assert absent.is_error is True
                assert absent.content[0].text == missing.content[0].text.replace(unknown, tool_name)

            message = "filesystem-off-" + uuid4().hex
            result = await client.call_tool(CONNECTOR_TOOL, {"message": message})
            assert result.is_error is False
            payload = result.structured_content
            if payload is None:
                payload = json.loads(result.content[0].text)
            assert payload["message"] == message
