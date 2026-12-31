import asyncio
import hashlib
import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx2
import jwt
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from pydantic import SecretStr

from live_runtime_tests.support.deletion import delete_group, delete_namespace, workspace_client
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.group_target import GroupTarget
from live_runtime_tests.support.filesystem.contracts import (
    FILESYSTEM, FILESYSTEM_TOOLS, check_mcp_view_url, file_resource_uri, sharing_write_payload, tool_payload,
)
from live_runtime_tests.support.filesystem.homes import NAMESPACE_ADMIN, HomeRuntime, caller_namespaces, home_runtime as home_runtime
from live_runtime_tests.support.filesystem.sharing import observed_recipient
from live_runtime_tests.support.filesystem.transfers import assert_transfer_succeeded, forwarded_mcp_transfer, transfer_upload
from live_runtime_tests.support.mcp import checked, mcp_client

pytestmark = pytest.mark.live_signed_identity

_AGENTS = "/api/admin/tokens/agents"
_METADATA = {"content_type": "text/plain", "attributes": {}}


@dataclass(frozen=True)
class _Workspace:
    api: httpx2.Client
    namespace_id: str
    root: str
    agent_id: str
    token: SecretStr
    revoke: Callable[[], None]

    def save(self, *, enabled: bool, write: bool) -> None:
        path = f"/api/admin/permissions/targets/agent/{self.agent_id}/filesystem-grants"
        state = checked(self.api.get(path))
        direct = [{"namespace_id": self.namespace_id, "access": "read_write"}] if write else []
        saved = checked(self.api.put(path, json={
            "expected_etag": state["etag"], "enabled": enabled, "node_shares_enabled": False, "direct": direct,
        }))
        row = next(item for item in saved["namespaces"] if item["namespace_id"] == self.namespace_id)
        assert [source["access"] for source in row["inherited"]] == ["read"]
        expected = "read_write" if write else "read"
        assert row["effective"] == (expected if enabled else "none")


def _clear_files(api: httpx2.Client, root: str) -> None:
    listing = checked(api.get(FILESYSTEM + "/browse", params={"node_id": root}))
    for entry in listing["entries"]:
        path = FILESYSTEM + "/nodes/" + entry["id"]
        checked(api.delete(path, headers={"If-Match": f'"{entry["revision"]}"'}), 204)


@pytest.fixture
def workspace(runtime_endpoints: RuntimeEndpoints) -> Iterator[_Workspace]:
    with workspace_client(runtime_endpoints) as api, ExitStack() as cleanup:
        group = "agent-files-" + uuid4().hex
        known = {item["group_id"] for item in checked(api.get("/api/admin/groups"))["groups"]}
        for name in ("admin", group):
            if name not in known:
                checked(api.post("/api/admin/groups", json={"group_id": name}), 204)
                cleanup.callback(delete_group, api, name)
        catalogue = api.get("/api/admin/groups")
        admin = GroupTarget.select(catalogue, "admin")
        target = GroupTarget.select(catalogue, group)
        namespace = checked(api.post(NAMESPACE_ADMIN, json={"name": group}), 201)
        cleanup.callback(delete_namespace, api, namespace["id"])
        namespace = admin.set_namespace_access(api, namespace, "read_write")
        cleanup.callback(_clear_files, api, namespace["root_node_id"])
        target.set_namespace_access(api, namespace, "read")
        issued = checked(api.post(_AGENTS, json={
            "display_name": group, "expires_at": None,
            "memberships": [target.membership],
        }), 201)
        agent = issued["metadata"]
        path = f'{_AGENTS}/{agent["agent_id"]}'
        cleanup.callback(lambda: checked(api.delete(f'{path}/credentials/{agent["credential_id"]}'), 204))
        revoke = cleanup.enter_context(ExitStack())
        revoke.callback(lambda: checked(api.delete(path), 204))
        yield _Workspace(api, namespace["id"], namespace["root_node_id"], agent["agent_id"], SecretStr(issued["token"]), revoke.close)


@pytest.mark.asyncio
async def test_personal_file_share_and_revocation_reach_both_public_workers(
    home_runtime: HomeRuntime, runtime_endpoints: RuntimeEndpoints,
) -> None:
    api = home_runtime.api
    with ExitStack() as cleanup:
        issued = checked(api.post(_AGENTS, json={
            "display_name": "Personal share " + uuid4().hex, "memberships": [], "expires_at": None,
        }), 201)
        agent = issued["metadata"]
        agent_id = agent["agent_id"]
        path = f"{_AGENTS}/{agent_id}"
        cleanup.callback(lambda: checked(api.delete(f'{path}/credentials/{agent["credential_id"]}'), 204))
        cleanup.callback(lambda: checked(api.delete(path), 204))
        grants = f"/api/admin/permissions/targets/agent/{agent_id}/filesystem-grants"
        state = checked(api.get(grants))
        checked(api.put(grants, json={
            "expected_etag": state["etag"], "enabled": True, "node_shares_enabled": True, "direct": [],
        }))
        root = caller_namespaces(api)[0]["root_node_id"]
        seed = tool_payload(await home_runtime.client.call_tool("filesystem_upload", {
            "parent_id": root, "name": uuid4().hex + ".txt", "metadata": _METADATA,
            "content": {"encoding": "utf-8", "text": "personal"},
        }))
        node = FILESYSTEM + "/nodes/" + seed["id"]
        cleanup.callback(lambda: checked(api.delete(node, headers={"If-Match": f'"{seed["revision"]}"'}), 204))
        access = node + "/access?recipient_type=managed"
        policy = checked(api.get(access))
        target = {"kind": "agent", "target_id": agent_id}
        grant = {"recipient": {"type": "managed", "target": target}, "permissions": ["discover", "read"]}
        checked(api.put(access, headers={"If-Match": f'"{policy["revision"]}"'}, json={"grants": [grant]}))
        token = issued["token"]
        async with mcp_client(runtime_endpoints.mcp_url, token) as first, mcp_client(
            os.environ["UMBOD_TEST_MCP_B_URL"], token,
        ) as second:
            browse = {"operation": "shared_with_me"}
            entry, = tool_payload(await first.call_tool("filesystem_browse", browse))["result"]["entries"]
            assert entry["id"] == seed["id"] and entry["parent_id"] == {}
            uri = file_resource_uri(entry["id"])
            assert (await second.read_resource(uri))[0].text == "personal"
            assert home_runtime.other_api.post("/api/me/identity-observations").status_code == 204
            claims = jwt.decode(os.environ["UMBOD_TEST_BEARER_TOKEN_B"], options={"verify_signature": False})
            search = {"node_id": entry["id"], "query": claims["name"], "recipient_type": "user"}
            with pytest.raises(ToolError, match="filesystem_permission_denied"):
                await first.call_tool("filesystem_search_sharing_recipients", search)
            grant["permissions"] = ["discover", "read", "share"]
            checked(api.put(access, headers={"If-Match": api.get(access).headers["etag"]}, json={"grants": [grant]}))
            recipient = await observed_recipient(first, entry["id"], claims["name"])
            command = {
                "node_id": entry["id"], "recipient": {"type": "user", "user_id": recipient["user_id"]},
                "permissions": ["discover", "read"],
            }
            delegated = sharing_write_payload(await second.call_tool("filesystem_share", command))
            assert delegated == {**command, "recursive": False, "changed": True}
            checked(api.put(access, headers={"If-Match": api.get(access).headers["etag"]}, json={"grants": []}))
            assert tool_payload(await first.call_tool("filesystem_browse", browse))["result"]["entries"] == []
            with pytest.raises(MCPError, match="filesystem_permission_denied"):
                await second.read_resource(uri)
            assert (await home_runtime.other_client.read_resource(uri))[0].text == "personal"


async def _filesystem_contract(client: Client[Any]) -> tuple[dict[str, Any], Any]:
    tools = {tool.name: tool for tool in await client.list_tools() if tool.name in FILESYSTEM_TOOLS}
    assert tools.keys() == FILESYSTEM_TOOLS
    template, = [
        item for item in await client.list_resource_templates() if str(item.uri_template) == "umbod://filesystem/files/{node_id}"
    ]
    return tools, template


async def _worker_upload(first: Client[Any], second: Client[Any], workspace: _Workspace) -> dict[str, Any]:
    data = b"agent"
    digest = hashlib.sha256(data).hexdigest()
    begun = tool_payload(await first.call_tool("filesystem_begin_upload", {
        "parent_id": workspace.root, "name": "agent.txt", "metadata": _METADATA,
        "size_bytes": len(data), "expected_sha256": digest,
    }))
    transfer = forwarded_mcp_transfer(begun, workspace.api.base_url)
    with httpx2.Client(timeout=30, follow_redirects=False) as anonymous:
        assert_transfer_succeeded(transfer_upload(anonymous, transfer, data))
    command = {"upload_id": begun["upload_id"]}
    receipt = tool_payload(await second.call_tool("filesystem_complete_upload", command))
    assert receipt["sha256"] == digest
    assert receipt == tool_payload(await first.call_tool("filesystem_complete_upload", command))
    node = receipt["node"]
    check_mcp_view_url(node)
    assert node["permissions"]["can_share"] and node["permissions"]["can_delete"]
    return node


@pytest.mark.asyncio
async def test_agent_files_follow_rest_changes_across_public_workers(
    workspace: _Workspace, home_runtime: HomeRuntime, runtime_endpoints: RuntimeEndpoints,
) -> None:
    seed = tool_payload(await home_runtime.client.call_tool("filesystem_upload", {
        "parent_id": workspace.root, "name": "seed.txt", "metadata": _METADATA,
        "content": {"encoding": "utf-8", "text": "human"},
    }))
    token = workspace.token.get_secret_value()
    secondary = os.environ["UMBOD_TEST_MCP_B_URL"]
    headers = {"Authorization": "Bearer " + token}
    transport = StreamableHttpTransport(secondary, headers=headers)
    async with mcp_client(runtime_endpoints.mcp_url, token) as first, Client(transport, mode="legacy") as second:
        assert "filesystem_browse" not in {tool.name for tool in await second.list_tools()}
        workspace.save(enabled=True, write=False)
        assert await _filesystem_contract(first) == await _filesystem_contract(home_runtime.client)
        homes = await asyncio.gather(*(
            client.call_tool("filesystem_browse", {"operation": "home"}) for client in (first, second)
        ))
        home, other = (tool_payload(response)["result"]["node"] for response in homes)
        assert home == other
        assert (await second.read_resource(file_resource_uri(seed["id"])))[0].text == "human"
        private = caller_namespaces(home_runtime.api)[0]
        assert home["id"] != private["root_node_id"]
        with pytest.raises(ToolError, match="filesystem_permission_denied"):
            await second.call_tool("get_filesystem_node", {"node_id": private["root_node_id"]})
        workspace.save(enabled=True, write=True)
        writable = tool_payload(await second.call_tool("get_filesystem_node", {"node_id": seed["id"]}))
        assert writable["permissions"]["can_delete"] is True
        assert writable["permissions"]["can_share"] is False
        inline = tool_payload(await first.call_tool("filesystem_upload", {
            "parent_id": workspace.root, "name": "inline.txt", "metadata": _METADATA,
            "content": {"encoding": "utf-8", "text": "inline"},
        }))
        assert (await second.read_resource(file_resource_uri(inline["id"])))[0].text == "inline"
        uploaded = await _worker_upload(first, second, workspace)
        uri = file_resource_uri(uploaded["id"])
        assert (await second.read_resource(uri))[0].text == "agent"
        workspace.save(enabled=True, write=False)
        with pytest.raises(ToolError, match="filesystem_permission_denied"):
            await second.call_tool("filesystem_replace_content", {
                "node_id": seed["id"], "expected_revision": seed["revision"],
                "content": {"encoding": "utf-8", "text": "denied"},
            })
        inspected = tool_payload(await first.call_tool("get_filesystem_node", {"node_id": uploaded["id"]}))
        assert inspected["permissions"] == uploaded["permissions"]
        parsed = urlsplit(inspected["download"]["url"])
        assert (parsed.scheme, parsed.netloc) == ("https", "umbod-runtime.kind.invalid")
        assert parsed.path == f'/api/filesystem/downloads/{uploaded["id"]}/transfer'
        url = home_runtime.api.base_url.join(f"{parsed.path}?{parsed.query}")
        response = httpx2.get(url, timeout=30, follow_redirects=False)
        assert response.status_code == 200 and response.content == b"agent"
        workspace.save(enabled=False, write=False)
        assert httpx2.get(url, timeout=30, follow_redirects=False).status_code == 404
        with pytest.raises(ToolError, match="not found or not authorized"):
            await first.call_tool("filesystem_browse", {"operation": "namespaces"})
        workspace.save(enabled=True, write=False)
        assert (await first.read_resource(uri))[0].text == "agent"
        assert httpx2.get(url, timeout=30, follow_redirects=False).status_code == 200
        workspace.revoke()
        assert httpx2.get(url, timeout=30, follow_redirects=False).status_code == 404
    assert (await home_runtime.second_client.read_resource(uri))[0].text == "agent"
    original = checked(home_runtime.api.get(FILESYSTEM + "/nodes/" + seed["id"]))
    assert original["permissions"] == seed["permissions"]
    assert (await home_runtime.second_client.read_resource(file_resource_uri(seed["id"])))[0].text == "human"
