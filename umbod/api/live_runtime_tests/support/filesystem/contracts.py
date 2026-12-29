import asyncio
import json
import time
from typing import Any
from uuid import UUID

import httpx2
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from mcp.types import ResourceLink



FILESYSTEM = "/api/me/filesystem"
STRUCTURAL_ROOT = "00000000-0000-0000-0000-000000000000"
RETIRED_TOOLS = frozenset({"get_filesystem_root"})
FILESYSTEM_TOOLS = frozenset({
    "filesystem_browse", "get_filesystem_node", "list_filesystem_children",
    "create_filesystem_file", "create_filesystem_directory", "filesystem_upload",
    "filesystem_begin_upload", "filesystem_complete_upload",
    "filesystem_delete_file", "filesystem_share", "filesystem_search_sharing_recipients",
    "update_filesystem_node", "filesystem_replace_content",
})


async def wait_for_filesystem_tools(
    client: Client[Any], required: set[str], excluded: frozenset[str] = frozenset(),
) -> set[str]:
    deadline = time.monotonic() + 15
    while True:
        names = {tool.name for tool in await client.list_tools()} & FILESYSTEM_TOOLS
        if required <= names and not names & excluded:
            return names
        assert time.monotonic() < deadline, f"Filesystem tools did not reconcile: {names}; required={required}; excluded={excluded}"
        await asyncio.sleep(0.1)


def tool_payload(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error
    payload = result.structured_content
    if payload is None:
        payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def file_resource_uri(node_id: str) -> str:
    return "umbod://filesystem/files/" + node_id


def file_resource_link(result: CallToolResult, node_id: str) -> str:
    links = [item for item in result.content if isinstance(item, ResourceLink)]
    link = next(item for item in links if str(item.uri) == file_resource_uri(node_id))
    return str(link.uri)


def check_access_metadata(node: dict[str, Any]) -> None:
    assert "sharing" not in node
    assert set(node["permissions"]) == {"can_discover", "can_read", "can_write", "can_delete", "can_share"}
    assert all(isinstance(value, bool) for value in node["permissions"].values())
    assert node["permissions"]["can_discover"] is True
    visibility = node["visible_to"]
    assert visibility["type"] in {"namespace", "restricted"}
    if visibility["type"] == "namespace":
        assert set(visibility) == {"type", "namespace_id", "kind", "name"}
        UUID(visibility["namespace_id"])
        assert visibility["kind"] in {"personal", "shared"}
        assert isinstance(visibility["name"], str) and visibility["name"]
    else:
        assert visibility == {"type": "restricted"}


def node_identity(node: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in node.items() if key not in {"permissions", "visible_to", "sharing", "view_url"}}


def check_mcp_view_url(node: dict[str, Any], identity_field: str = "id") -> None:
    assert node["view_url"] == f"https://umbod.example.invalid/files?node={node[identity_field]}"


def mcp_node_summary(node: dict[str, Any]) -> dict[str, Any]:
    check_mcp_view_url(node)
    sharing = node["sharing"]
    assert sharing["can_share"] is node["permissions"]["can_share"]
    if sharing["can_share"]:
        assert set(sharing) == {"can_share", "grants"}
        assert isinstance(sharing["grants"], list)
    else:
        assert sharing == {"can_share": False}
    summary = {key: value for key, value in node.items() if key not in {"sharing", "view_url"}}
    check_access_metadata(summary)
    return summary


def sharing_write_payload(result: CallToolResult) -> dict[str, Any]:
    payload = tool_payload(result)
    check_mcp_view_url(payload, "node_id")
    assert payload["visible_to"]["type"] in {"namespace", "restricted"}
    assert type(payload["recursive"]) is bool
    return {key: value for key, value in payload.items() if key not in {"visible_to", "view_url"}}


def checked_summary(response: httpx2.Response, status: int) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    if status == 201 and payload["kind"] == "directory":
        assert payload.pop("inheritance") == "inherit"
    assert set(payload) == {
        "id", "parent_id", "name", "kind", "metadata", "created_at", "updated_at", "revision",
        "permissions", "visible_to",
    }
    check_access_metadata(payload)
    return payload


def checked_namespace_browse(response: httpx2.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert set(payload) == {"node", "entries", "breadcrumbs", "capabilities", "truncated"}
    node = payload["node"]
    assert set(node) == {
        "id", "parent_id", "name", "kind", "metadata", "created_at", "updated_at", "revision",
        "permissions", "visible_to",
    }
    check_access_metadata(node)
    assert node["id"] != STRUCTURAL_ROOT
    assert node["visible_to"]["type"] == "namespace"
    assert node["kind"] == "directory"
    assert payload["breadcrumbs"] == {
        "items": [{"id": node["id"], "name": node["name"], "kind": "directory"}],
        "complete": True,
    }
    return node


def checked_breadcrumbs(
    response: httpx2.Response, nodes: list[dict[str, Any]], complete: bool,
) -> None:
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "items": [{field: node[field] for field in ("id", "name", "kind")} for node in nodes],
        "complete": complete,
    }
