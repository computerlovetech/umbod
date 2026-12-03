from uuid import UUID, uuid4

import pytest
from fastmcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import BlobResourceContents, ResourceLink, TextResourceContents

from umbod.core.filesystem import Permission

from .conftest import FilesystemMcp
from .test_read import publish
from .test_visibility import grant, select_caller

TOOL = "filesystem_replace_content"


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding,body,mime", [
    ("utf-8", "Hej, Søren 👋", "text/plain"),
    ("utf-8", "", "text/plain"),
    ("base64", "AP8=", "application/octet-stream"),
])
async def test_agent_reads_revises_and_rereads_same_file(
    filesystem_invocation_mcp: FilesystemMcp, encoding: str, body: str, mime: str,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        node = await publish(client, b"original", mime)
        uri = f"umbod://filesystem/files/{node['id']}"
        original, = await client.read_resource(uri)
        result = await client.call_tool(TOOL, {
            "node_id": node["id"], "expected_revision": original.meta["revision"],
            "content": {"encoding": encoding, "text" if encoding == "utf-8" else "data": body},
        })
        revised = result.structured_content
        for field in ("id", "name", "parent_id", "metadata", "created_at", "permissions", "visible_to", "view_url"):
            assert revised[field] == node[field]
        assert revised["revision"] == original.meta["revision"] + 1
        assert any(isinstance(item, ResourceLink) and str(item.uri) == uri for item in result.content)
        current, = await client.read_resource(uri)
        assert current.meta["revision"] == revised["revision"]
        if encoding == "utf-8":
            assert isinstance(current, TextResourceContents) and current.text == body
        else:
            assert isinstance(current, BlobResourceContents) and current.blob == body


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["stale", "renamed", "missing-revision", "invalid-base64"])
async def test_rejected_replacement_preserves_current_file(
    filesystem_invocation_mcp: FilesystemMcp, reason: str,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        node = await publish(client, b"original", "text/plain")
        uri = f"umbod://filesystem/files/{node['id']}"
        request = {"node_id": node["id"], "expected_revision": node["revision"],
                   "content": {"encoding": "utf-8", "text": "proposed"}}
        if reason == "renamed":
            await client.call_tool("update_filesystem_node", {
                "node_id": node["id"], "expected_revision": node["revision"], "name": "renamed.txt",
            })
        elif reason == "stale":
            await client.call_tool(TOOL, {**request, "content": {"encoding": "utf-8", "text": "winner"}})
        elif reason == "missing-revision":
            del request["expected_revision"]
        else:
            request["content"] = {"encoding": "base64", "data": "invalid!"}
        before = await client.read_resource(uri)
        rejected = await client.call_tool(TOOL, request, raise_on_error=False)
        assert rejected.is_error
        if reason in {"stale", "renamed"}:
            assert "filesystem_revision_conflict" in rejected.content[0].text
        else:
            assert ("base64" if reason == "invalid-base64" else "expected_revision") in str(rejected.content)
        assert await client.read_resource(uri) == before


@pytest.mark.asyncio
async def test_write_grant_replaces_content_without_disclosing_existing_bytes(
    filesystem_mcp: FilesystemMcp,
) -> None:
    async with Client(filesystem_mcp.server) as alice:
        node = await publish(alice, b"private original text", "text/plain")
    await grant(filesystem_mcp, UUID(node["id"]), "bob", {Permission.DISCOVER, Permission.WRITE})
    await filesystem_mcp.runtime.reconcile()
    select_caller(filesystem_mcp, "bob")
    async with Client(filesystem_mcp.server) as bob:
        assert TOOL in {tool.name for tool in await bob.list_tools()}
        result = await bob.call_tool(TOOL, {
            "node_id": node["id"], "expected_revision": node["revision"], "content": {"encoding": "utf-8", "text": "new text"},
        })
        assert result.structured_content["permissions"]["can_read"] is False
        assert "private original text" not in str(result.content)
        with pytest.raises(MCPError):
            await bob.read_resource(f"umbod://filesystem/files/{node['id']}")
    select_caller(filesystem_mcp, "alice", ("writers",))
    async with Client(filesystem_mcp.server) as alice:
        current, = await alice.read_resource(f"umbod://filesystem/files/{node['id']}")
        assert current.text == "new text"


@pytest.mark.asyncio
@pytest.mark.parametrize("size,accepted", [(10_485_760, True), (10_485_761, False)])
async def test_inline_replacement_cap_in_decoded_bytes(
    filesystem_invocation_mcp: FilesystemMcp, size: int, accepted: bool,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        node = await publish(client, b"original", "text/plain")
        result = await client.call_tool(TOOL, {
            "node_id": node["id"], "expected_revision": node["revision"],
            "content": {"encoding": "utf-8", "text": "é" * (size // 2) + "x" * (size % 2)},
        }, raise_on_error=False)
        if accepted:
            assert result.structured_content["revision"] == node["revision"] + 1
        else:
            assert result.is_error
            assert "filesystem_replacement_too_large" in result.content[0].text
            original, = await client.read_resource(f"umbod://filesystem/files/{node['id']}")
            assert original.text == "original" and original.meta["revision"] == node["revision"]


@pytest.mark.asyncio
async def test_hidden_and_missing_replacement_targets_are_indistinguishable(
    filesystem_invocation_mcp: FilesystemMcp,
) -> None:
    filesystem = filesystem_invocation_mcp
    async with Client(filesystem.server) as alice:
        node = await publish(alice, b"secret", "text/plain")
    select_caller(filesystem, "bob")
    async with Client(filesystem.server) as bob:
        arguments = {"expected_revision": node["revision"], "content": {"encoding": "utf-8", "text": "new"}}
        denied = await bob.call_tool(TOOL, {**arguments, "node_id": node["id"]}, raise_on_error=False)
        missing = await bob.call_tool(TOOL, {**arguments, "node_id": str(uuid4())}, raise_on_error=False)
        assert denied.is_error and missing.is_error
        assert "filesystem_permission_denied" in denied.content[0].text
        assert denied.content[0].text == missing.content[0].text
    select_caller(filesystem, "alice", ("writers",))
    async with Client(filesystem.server) as alice:
        original, = await alice.read_resource(f"umbod://filesystem/files/{node['id']}")
        assert original.text == "secret" and original.meta["revision"] == node["revision"]
