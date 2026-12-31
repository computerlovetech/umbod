import os
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from mcp.shared.exceptions import MCPError
from pydantic import SecretStr

from live_runtime_tests.support.deletion import delete_group
from live_runtime_tests.support.filesystem.contracts import FILESYSTEM, file_resource_uri, tool_payload
from live_runtime_tests.support.filesystem.homes import NAMESPACE_ADMIN, HomeRuntime
from live_runtime_tests.support.filesystem.transfers import assert_transfer_succeeded, transfer_upload
from live_runtime_tests.support.group_target import group_target
from live_runtime_tests.support.mcp import event_request

from .test_sharing import replace_access

pytestmark = pytest.mark.live_signed_identity

_METADATA = {"content_type": {}, "attributes": {}}
_NODES = FILESYSTEM + "/nodes/"


@pytest.fixture
def shared_root(home_runtime: HomeRuntime) -> Iterator[str]:
    api = home_runtime.api
    groups = api.get("/api/admin/groups")
    assert groups.status_code == 200
    existing = any(group["group_id"] == "admin" for group in groups.json()["groups"])
    assert api.post("/api/admin/groups", json={"group_id": "admin"}).status_code == 204
    try:
        target = group_target(api, "admin")
        created = api.post(NAMESPACE_ADMIN, json={"name": "boundary-" + uuid4().hex})
        assert created.status_code == 201, created.text
        namespace = target.set_namespace_access(api, created.json(), "read_write")
        try:
            yield namespace["root_node_id"]
        finally:
            target.set_namespace_access(api, namespace, "none")
    finally:
        if not existing:
            delete_group(api, "admin")


def _set_mode(api: httpx2.Client, directory: str, mode: str) -> dict[str, Any]:
    access = _NODES + directory + "/access"
    current = api.get(access)
    assert current.status_code == 200
    assert current.json()["can_edit_inheritance"] is True
    updated = api.put(access + "/inheritance", headers={"If-Match": current.headers["etag"]}, json={"inheritance": mode})
    assert updated.status_code == 200, updated.text
    assert updated.headers["etag"] != current.headers["etag"]
    return updated.json()


@pytest.mark.asyncio
async def test_rest_mode_changes_revoke_mcp_resources_and_staged_uploads_across_workers(
    home_runtime: HomeRuntime, shared_root: str,
) -> None:
    runtime = home_runtime
    directory = tool_payload(await runtime.client.call_tool("create_filesystem_directory", {
        "parent_id": shared_root, "name": "protected", "metadata": _METADATA, "inheritance": "independent",
    }))
    assert directory["inheritance"] == "independent"
    folder = directory["id"]
    assert runtime.other_api.get(_NODES + folder).status_code == 403
    file = tool_payload(await runtime.client.call_tool("filesystem_upload", {
        "parent_id": folder, "name": "report.txt", "metadata": {"content_type": "text/plain", "attributes": {}},
        "content": {"encoding": "utf-8", "text": "report"},
    }))
    resource = file_resource_uri(file["id"])
    stream = _NODES + file["id"] + "/content?delivery=stream"
    assert _set_mode(runtime.api, folder, "inherit")["inheritance"] == "inherit"
    assert runtime.other_api.get(_NODES + file["id"]).json()["permissions"]["can_write"] is True
    assert (await runtime.other_client.read_resource(resource))[0].text == "report"
    pending = runtime.other_api.post(_NODES + folder + "/uploads", json={
        "name": "pending.bin", "size_bytes": 3, "metadata": {"content_type": "application/octet-stream", "attributes": {}},
    })
    assert pending.status_code == 201
    upload = pending.json()
    assert_transfer_succeeded(transfer_upload(runtime.other_api, upload["transfer"], b"abc"))
    assert _set_mode(runtime.api, folder, "independent")["inheritance"] == "independent"
    assert runtime.other_api.post(upload["complete_url"]).status_code == 403
    assert runtime.other_api.get(stream).status_code == 403
    with pytest.raises(MCPError, match="filesystem_permission_denied"):
        await runtime.other_client.read_resource(resource)
    try:
        await runtime.client.call_tool("filesystem_share", {
            "node_id": folder, "group_id": "admin", "permissions": ["discover", "read"], "recursive": True,
        })
        assert runtime.other_api.get(stream).content == b"report"
        assert (await runtime.other_client.read_resource(resource))[0].text == "report"
        denied = await runtime.other_client.call_tool("filesystem_replace_content", {
            "node_id": file["id"], "expected_revision": file["revision"], "content": {"encoding": "utf-8", "text": "changed"},
        }, raise_on_error=False)
        assert denied.is_error and "filesystem_permission_denied" in denied.content[0].text
    finally:
        assert replace_access(runtime.api, folder, "group", []).status_code == 200
    assert runtime.other_api.get(stream).status_code == 403
    with pytest.raises(MCPError, match="filesystem_permission_denied"):
        await runtime.other_client.read_resource(resource)
    assert runtime.api.get(stream).content == b"report"


@pytest.mark.asyncio
async def test_parent_only_reader_cannot_replay_hidden_child_creation_or_deletion(
    home_runtime: HomeRuntime, shared_root: str, other_upload_token: SecretStr,
) -> None:
    api = home_runtime.api
    created = api.post(_NODES + shared_root + "/directories", json={
        "name": "watched", "metadata": _METADATA, "inheritance": "independent",
    })
    assert created.status_code == 201
    assert created.json()["inheritance"] == "independent"
    folder = created.json()["id"]
    subscriptions = [{"name": "filesystem.directory." + kind, "arguments": {"node_id": folder}}
                     for kind in ("child_created", "child_removed")]
    try:
        await home_runtime.client.call_tool("filesystem_share", {
            "node_id": folder, "group_id": "admin", "permissions": ["discover", "read"], "recursive": False,
        })
        with httpx2.Client(
            base_url=os.environ["UMBOD_TEST_MCP_B_URL"], timeout=30,
            headers={"Authorization": "Bearer " + other_upload_token.get_secret_value()},
        ) as watcher:
            for subscription in subscriptions:
                subscription["cursor"] = event_request(watcher, "events/poll", **subscription, cursor=None)["cursor"]
            hidden = tool_payload(await home_runtime.client.call_tool("create_filesystem_file", {
                "parent_id": folder, "name": "hidden.txt", "metadata": _METADATA,
            }))
            path = _NODES + hidden["id"]
            assert home_runtime.other_api.get(path).status_code == 403
            assert api.delete(path, headers={"If-Match": f'"{hidden["revision"]}"'}).status_code == 204
            for subscription in subscriptions:
                page = event_request(watcher, "events/poll", **subscription)
                assert page["events"] == []
                assert page["cursor"] != subscription["cursor"]
                assert hidden["id"] not in str(page)
    finally:
        assert replace_access(api, folder, "group", []).status_code == 200
