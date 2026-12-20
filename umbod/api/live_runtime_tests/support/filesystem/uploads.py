import os
import ssl
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import httpx2
import pytest
import pytest_asyncio
from fastmcp import Client
from pydantic import SecretStr

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.filesystem.contracts import (
    FILESYSTEM, checked_namespace_browse, tool_payload, wait_for_filesystem_tools,
)
from live_runtime_tests.support.mcp import mcp_client, proxy_token


@dataclass
class NativeUploadRuntime:
    api: httpx2.Client
    client: Client[Any]
    directory_id: str


def _upload_token(url: str, bearer: str) -> SecretStr:
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity:
        return SecretStr(proxy_token(url, bearer, identity))


@pytest.fixture(scope="module")
def upload_token(runtime_endpoints: RuntimeEndpoints) -> SecretStr:
    return _upload_token(runtime_endpoints.mcp_url, runtime_endpoints.bearer_token)


@pytest.fixture(scope="module")
def other_upload_token() -> SecretStr:
    return _upload_token(os.environ["UMBOD_TEST_MCP_B_URL"], os.environ["UMBOD_TEST_BEARER_TOKEN_B"])


@pytest_asyncio.fixture
async def upload_client(runtime_endpoints: RuntimeEndpoints, upload_token: SecretStr) -> AsyncIterator[Client[Any]]:
    async with mcp_client(runtime_endpoints.mcp_url, upload_token.get_secret_value()) as client:
        await wait_for_filesystem_tools(client, {"create_filesystem_directory", "filesystem_upload"})
        yield client


@pytest_asyncio.fixture
async def other_upload_client(other_upload_token: SecretStr) -> AsyncIterator[Client[Any]]:
    async with mcp_client(os.environ["UMBOD_TEST_MCP_B_URL"], other_upload_token.get_secret_value()) as client:
        await wait_for_filesystem_tools(client, {"filesystem_upload"})
        yield client


@pytest.fixture
def other_upload_api(runtime_endpoints: RuntimeEndpoints) -> Iterator[httpx2.Client]:
    headers = {"Authorization": "Bearer " + os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=30) as api:
        yield api


@pytest_asyncio.fixture
async def native_upload_runtime(
    runtime_endpoints: RuntimeEndpoints, upload_client: Client[Any],
) -> AsyncIterator[NativeUploadRuntime]:
    headers = {"Authorization": "Bearer " + runtime_endpoints.bearer_token}
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as api:
        root = checked_namespace_browse(api.get(FILESYSTEM + "/browse"))
        directory = tool_payload(await upload_client.call_tool("create_filesystem_directory", {
            "parent_id": root["id"], "name": "native-upload-" + uuid4().hex,
            "metadata": {"content_type": "application/octet-stream", "attributes": {}},
        }))
        yield NativeUploadRuntime(api, upload_client, directory["id"])
