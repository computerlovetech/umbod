import os
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx2
import jwt
import pytest
import pytest_asyncio
from fastmcp import Client

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.filesystem.contracts import (
    FILESYSTEM, STRUCTURAL_ROOT, wait_for_filesystem_tools,
)
from live_runtime_tests.support.mcp import mcp_client, proxy_token


NAMESPACE_ADMIN = "/api/admin/filesystem/namespaces"


@dataclass
class HomeRuntime:
    api: httpx2.Client
    other_api: httpx2.Client
    client: Client[Any]
    second_client: Client[Any]
    other_client: Client[Any]


@pytest_asyncio.fixture
async def home_runtime(runtime_endpoints: RuntimeEndpoints) -> AsyncIterator[HomeRuntime]:
    if jwt.get_unverified_header(runtime_endpoints.bearer_token).get("alg") != "RS256":
        pytest.skip("Requires the runner's signed personal-runtime phase")
    second_mcp = os.environ["UMBOD_TEST_MCP_B_URL"]
    other_bearer = os.environ["UMBOD_TEST_BEARER_TOKEN_B"]
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(
        base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], timeout=30,
        headers={"Authorization": "Bearer " + runtime_endpoints.bearer_token},
    ) as api, httpx2.Client(
        base_url=runtime_endpoints.api_base_url, timeout=30,
        headers={"Authorization": "Bearer " + other_bearer},
    ) as other_api, httpx2.Client(
        base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30,
    ) as identity:
        assert api.get(FILESYSTEM + "/browse", params={"node_id": STRUCTURAL_ROOT}).status_code == 403
        assert other_api.get(FILESYSTEM + "/browse", params={"node_id": STRUCTURAL_ROOT}).status_code == 403
        token = proxy_token(runtime_endpoints.mcp_url, runtime_endpoints.bearer_token, identity)
        second_token = proxy_token(second_mcp, runtime_endpoints.bearer_token, identity)
        other_token = proxy_token(second_mcp, other_bearer, identity)
        async with mcp_client(runtime_endpoints.mcp_url, token) as client, mcp_client(
            second_mcp, second_token,
        ) as second_client, mcp_client(second_mcp, other_token) as other_client:
            await wait_for_filesystem_tools(client, {"filesystem_browse"})
            await wait_for_filesystem_tools(other_client, {"filesystem_browse"})
            yield HomeRuntime(api, other_api, client, second_client, other_client)


def caller_namespaces(api: httpx2.Client) -> list[dict[str, Any]]:
    response = api.get(FILESYSTEM + "/namespaces")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    namespaces = response.json()["namespaces"]
    assert namespaces[0]["kind"] == "personal"
    assert len([item for item in namespaces if item["kind"] == "personal"]) == 1
    assert all(set(item) == {"id", "root_node_id", "name", "description", "kind", "permissions"} for item in namespaces)
    return namespaces
