import os
import ssl
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import httpx2
import pytest
import pytest_asyncio
from fastmcp import Client
from jsonschema import validate
from pydantic import SecretStr

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.filesystem.contracts import (
    FILESYSTEM,
    checked_namespace_browse,
    checked_summary,
    file_resource_uri,
    tool_payload,
)
from live_runtime_tests.support.mcp import checked, proxy_token

pytestmark = pytest.mark.live_signed_identity

_PROTOCOL = "2026-07-28"
_CONTENT_CHANGED = "filesystem.file.content_changed"


def _request(client: httpx2.Client, method: str, **params: Any) -> dict[str, Any]:
    headers = {"Mcp-Method": method, "MCP-Protocol-Version": _PROTOCOL, "Accept": "application/json, text/event-stream"}
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": _PROTOCOL,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    body = {"jsonrpc": "2.0", "id": uuid4().hex, "method": method, "params": params}
    return checked(client.post(str(client.base_url).rstrip("/"), headers=headers, json=body))["result"]


@pytest.fixture
def event_clients(runtime_endpoints: RuntimeEndpoints, upload_token: SecretStr) -> Iterator[tuple[httpx2.Client, httpx2.Client]]:
    second_url = os.environ["UMBOD_TEST_MCP_B_URL"]
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity:
        second_token = proxy_token(second_url, runtime_endpoints.bearer_token, identity)
    with httpx2.Client(
        base_url=runtime_endpoints.mcp_url, headers={"Authorization": "Bearer " + upload_token.get_secret_value()}, timeout=30,
    ) as first, httpx2.Client(
        base_url=second_url, headers={"Authorization": "Bearer " + second_token}, timeout=30,
    ) as second:
        yield first, second


@pytest_asyncio.fixture
async def watched_file(runtime_endpoints: RuntimeEndpoints, upload_client: Client[Any]) -> AsyncIterator[dict[str, Any]]:
    headers = {"Authorization": "Bearer " + runtime_endpoints.bearer_token}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=30) as api:
        root = checked_namespace_browse(api.get(FILESYSTEM + "/browse"))
        file = tool_payload(await upload_client.call_tool("create_filesystem_file", {
            "parent_id": root["id"], "name": "events-" + uuid4().hex,
            "metadata": {"content_type": "text/plain", "attributes": {}},
        }))
        path = FILESYSTEM + "/nodes/" + file["id"]
        try:
            yield file
        finally:
            current = checked_summary(api.get(path), 200)
            checked(api.delete(path, headers={"If-Match": f'"{current["revision"]}"'}), 204)


@pytest.mark.asyncio
async def test_file_change_can_be_replayed_on_another_mcp_replica(
    event_clients: tuple[httpx2.Client, httpx2.Client], watched_file: dict[str, Any], upload_client: Client[Any],
) -> None:
    first, second = event_clients
    discovery = _request(first, "server/discover")
    assert "events" not in discovery["capabilities"]
    assert discovery["capabilities"]["extensions"]["io.modelcontextprotocol/events"] == {}
    listing = _request(first, "events/list")
    assert listing["resultType"] == "complete"
    descriptor = next(event for event in listing["events"] if event["name"] == _CONTENT_CHANGED)
    assert descriptor["delivery"] == ["poll", "webhook"]
    assert "title" not in descriptor["inputSchema"]
    assert [event["name"] for event in listing["events"]] == sorted(event["name"] for event in listing["events"])
    arguments = {"node_id": watched_file["id"]}
    validate(arguments, descriptor["inputSchema"])
    subscription = {"name": _CONTENT_CHANGED, "arguments": arguments}
    start = _request(first, "events/poll", **subscription, cursor=None)
    assert start["events"] == []
    assert start["cursor"]
    assert start["nextPollMs"] == 5000
    assert start["truncated"] is start["hasMore"] is False

    updated = tool_payload(await upload_client.call_tool("filesystem_replace_content", {
        **arguments, "expected_revision": watched_file["revision"], "content": {"encoding": "utf-8", "text": "changed"},
    }))

    page = _request(second, "events/poll", **subscription, cursor=start["cursor"])
    assert page["resultType"] == "complete"
    assert page["cursor"]
    assert page["truncated"] is page["hasMore"] is False
    (event,) = page["events"]
    assert event["name"] == _CONTENT_CHANGED
    validate(event["data"], descriptor["payloadSchema"])
    assert event["data"] == {**arguments, "revision": updated["revision"], "uri": file_resource_uri(watched_file["id"])}
    replay = _request(first, "events/poll", **subscription, cursor=start["cursor"])
    assert replay["events"][0]["eventId"] == event["eventId"]
    assert _request(first, "events/poll", **subscription, cursor=page["cursor"])["events"] == []

    first.headers["User-Agent"] = "openai-mcp/1"
    automatic = _request(first, "server/discover")["capabilities"]
    assert "events" not in automatic
    assert automatic["extensions"]["io.modelcontextprotocol/events"] == {}
    historical = _request(first, "events/list")
    selected = historical["events"][0]
    assert selected["name"] == _CONTENT_CHANGED
    assert selected["delivery"] == ["poll", "webhook"]
    assert selected["inputSchema"] == {
        "title": "Subscription", "type": "object", "additionalProperties": False,
        "properties": {"node_id": {"title": "Node Id", "type": "string", "format": "uuid"}},
        "required": ["node_id"],
    }
