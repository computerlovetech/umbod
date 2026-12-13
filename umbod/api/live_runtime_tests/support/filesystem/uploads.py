import os
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import uuid4

import httpx
import pytest_asyncio
from fastmcp import Client

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.filesystem.contracts import (
    FILESYSTEM, checked_namespace_browse, tool_payload, wait_for_filesystem_tools,
)
from live_runtime_tests.support.mcp import mcp_client, proxy_token


@dataclass
class NativeUploadRuntime:
    api: httpx.Client
    other_api: httpx.Client
    client: Client
    other_client: Client
    directory_id: str


@pytest_asyncio.fixture
async def native_upload_runtime(runtime_endpoints: RuntimeEndpoints) -> AsyncIterator[NativeUploadRuntime]:
    second_api = os.environ["UMBOD_TEST_API_B_BASE_URL"]
    second_mcp = os.environ["UMBOD_TEST_MCP_B_URL"]
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx.Client(base_url=second_api, headers={
        "Authorization": "Bearer " + runtime_endpoints.bearer_token,
    }, timeout=30) as api, httpx.Client(base_url=runtime_endpoints.api_base_url, headers={
        "Authorization": "Bearer " + os.environ["UMBOD_TEST_BEARER_TOKEN_B"],
    }, timeout=30) as other_api, httpx.Client(
        base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30,
    ) as identity:
        root = checked_namespace_browse(api.get(FILESYSTEM + "/browse"))
        token = proxy_token(runtime_endpoints.mcp_url, runtime_endpoints.bearer_token, identity)
        other_token = proxy_token(second_mcp, os.environ["UMBOD_TEST_BEARER_TOKEN_B"], identity)
        async with mcp_client(runtime_endpoints.mcp_url, token) as client, mcp_client(second_mcp, other_token) as other_client:
            await wait_for_filesystem_tools(client, {"create_filesystem_directory", "filesystem_upload"})
            await wait_for_filesystem_tools(other_client, {"filesystem_upload"})
            directory = tool_payload(await client.call_tool("create_filesystem_directory", {
                "parent_id": root["id"], "name": "native-upload-" + uuid4().hex,
                "metadata": {"content_type": "application/octet-stream", "attributes": {}},
            }))
            yield NativeUploadRuntime(api, other_api, client, other_client, directory["id"])
