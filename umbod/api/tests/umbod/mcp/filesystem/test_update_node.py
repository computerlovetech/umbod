import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID

import pytest
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from jsonschema import validate
from mcp.types import ResourceLink

from umbod.core.responses import ToolFailureMetadata
from umbod.mcp.responses.adapter import RESPONSE_METADATA_KEY
from umbod.core.filesystem import AccessGrant, Permission, Principal, PrincipalType
from umbod.infrastructure import create_access_control_driver, create_filesystem_transactions
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.filesystem.models import NodeMetadata, UnspecifiedContentType
from umbod.core.filesystem.transactions import FilesystemSession
from umbod.core.filesystem.updates import NodeChanges, NodeUpdateService
from .conftest import FilesystemMcp, create_home_node
from .test_browsing import create_node
from .test_tools import root_id
from .test_visibility import listed_tools, shared_namespace, save_namespace_access, select_caller

TOOL = "update_filesystem_node"


def _assert_private_failure(result: CallToolResult, code: str, private: tuple[str, ...]) -> None:
    assert result.is_error
    assert result.content[0].text.startswith(f"{code}:")
    assert result.structured_content is None
    assert not any(isinstance(item, ResourceLink) for item in result.content)
    rendered = json.dumps([result.meta, [item.model_dump(mode="json") for item in result.content]])
    for detail in (*private, "/files?node=", "visible_to", "can_discover", "can_share", "view_url"):
        assert detail not in rendered


@pytest.mark.asyncio
async def test_move_rejects_loss_of_recursive_access_without_disclosing_or_moving_the_file(
    filesystem_invocation_mcp: FilesystemMcp,
) -> None:
    filesystem = filesystem_invocation_mcp
    async with Client(filesystem.server) as client:
        root = await root_id(client)
        source = await create_node(client, root, "inherited-source", "directory")
        destination = await create_node(client, root, "direct-destination", "directory")
        node_id = await create_node(client, source, "moving-file", "file")
    policies = create_access_control_driver(database=filesystem.database)
    principal = Principal(type=PrincipalType.USER, issuer="https://issuer", id="bob")
    for parent_id, recursive in ((source, True), (destination, False)):
        await policies.add_grant(AccessGrant(
            node_id=UUID(parent_id), principal=principal,
            permissions={Permission.DISCOVER, Permission.WRITE}, recursive=recursive,
        ))
    select_caller(filesystem, "bob")
    async with Client(filesystem.server) as client:
        result = await client.call_tool(TOOL, {
            "node_id": node_id, "parent_id": destination, "expected_revision": 1,
        }, raise_on_error=False)
        _assert_private_failure(result, "filesystem_invalid_move", (node_id, source, destination, "moving-file"))
        retained = await client.call_tool("get_filesystem_node", {"node_id": node_id})
        assert retained.structured_content["permissions"]["can_write"] is True
        assert retained.structured_content["visible_to"] == {"type": "restricted"}
        assert retained.structured_content["sharing"] == {"can_share": False}
    select_caller(filesystem, "alice", ("writers",))
    async with Client(filesystem.server) as client:
        inspected = await client.call_tool("get_filesystem_node", {"node_id": node_id})
        assert inspected.structured_content["parent_id"] == source
        assert inspected.structured_content["revision"] == 1
        children = await client.call_tool("list_filesystem_children", {"parent_id": destination})
        assert children.structured_content == {"nodes": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["file", "directory"])
async def test_node_update_schema_description_browsing_and_clearing(
    filesystem_invocation_mcp: FilesystemMcp, kind: Literal["file", "directory"],
) -> None:
    filesystem = filesystem_invocation_mcp
    description = 'What is here\nforged row\r"when to read"'
    created = await create_home_node(filesystem, "described", kind)
    node_id = str(created.id)
    async with Client(filesystem.server) as client:
        tools = await client.list_tools()
        assert "update_filesystem_description" not in {tool.name for tool in tools}
        descriptor = next(tool for tool in tools if tool.name == TOOL)
        assert descriptor.input_schema["required"] == ["node_id", "expected_revision"]
        assert descriptor.input_schema["properties"]["expected_revision"]["minimum"] == 1
        assert "when to read" in json.dumps(descriptor.input_schema)
        assert descriptor.annotations.read_only_hint is False
        assert descriptor.annotations.destructive_hint is False
        assert descriptor.annotations.idempotent_hint is False
        assert descriptor.annotations.open_world_hint is False
        assert "Moves must stay within the same namespace" in descriptor.description
        assert "same namespace and permission boundary" in descriptor.description
        assert "Independent directories and their ancestors cannot be moved" in descriptor.description
        assert "Direct grants are preserved" in descriptor.description
        assert "recursive folder access" in descriptor.description
        assert "can_discover=false" in descriptor.description
        arguments = {
            "node_id": node_id, "metadata": {"attributes": {"description": description, "team": "research"}},
            "expected_revision": 1,
        }
        validate(arguments, descriptor.input_schema)
        updated = await client.call_tool(TOOL, arguments)
        validate(updated.structured_content, descriptor.output_schema)
        node = updated.structured_content
        assert node["metadata"]["attributes"] == {"description": description, "team": "research"}
        assert node["revision"] == 2
        assert node["view_url"] == f"https://admin.example/files?node={node_id}"
        assert any(isinstance(item, ResourceLink) for item in updated.content) == (kind == "file")
        for operation in ("ls", "tree"):
            result = await client.call_tool("filesystem_browse", {"operation": operation, "target": {"type": "node", "node_id": str(created.parent_id)}})
            assert "description=" + json.dumps(description) in result.content[0].text
            assert "\nforged row" not in result.content[0].text
        cleared = await client.call_tool(TOOL, {
            "node_id": node_id, "metadata": {"attributes": {"description": ""}}, "expected_revision": 2,
        })
        assert cleared.structured_content["metadata"]["attributes"] == {"team": "research"}
        assert cleared.structured_content["revision"] == 3
    assert filesystem.content.put_count == 0


@pytest.mark.asyncio
async def test_stale_node_update_returns_revision_conflict(filesystem_invocation_mcp: FilesystemMcp) -> None:
    filesystem = filesystem_invocation_mcp
    node = await create_home_node(filesystem, "file", "file")
    await filesystem.services.updates().update_node(
        filesystem.callers.current.get(), node.id, NodeChanges(name="renamed").to_core_patch(), expected_revision=node.revision,
    )
    async with Client(filesystem.server) as client:
        result = await client.call_tool(TOOL, {
            "node_id": str(node.id), "expected_revision": node.revision,
            "metadata": {"attributes": {"description": "stale"}},
        }, raise_on_error=False)
    assert result.is_error
    assert result.content[0].text == "filesystem_revision_conflict: Filesystem revision conflict. Read the current node, review its changes, and retry with its current revision."
    assert filesystem_invocation_mcp.content.put_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["file", "directory"])
@pytest.mark.parametrize("content_type", ["text/markdown", {}])
async def test_node_update_partial_metadata_preserves_attributes_and_placement(
    filesystem_invocation_mcp: FilesystemMcp, kind: str, content_type: object,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        node_id = await create_node(client, await root_id(client), "node", kind)
        initial = await client.call_tool(TOOL, {
            "node_id": node_id, "metadata": {"attributes": {"description": "Read for context", "team": "research"}},
            "expected_revision": 1,
        })
        updated = await client.call_tool(TOOL, {
            "node_id": node_id, "metadata": {"content_type": content_type}, "expected_revision": 2,
        })
        assert updated.structured_content["metadata"] == {
            "attributes": {"description": "Read for context", "team": "research"}, "content_type": content_type,
        }
        for field in ("id", "name", "parent_id", "kind", "created_at"):
            assert updated.structured_content[field] == initial.structured_content[field]
        assert updated.structured_content["revision"] == 3
        attributes_only = await client.call_tool(TOOL, {
            "node_id": node_id, "metadata": {"attributes": {"tag": "release"}}, "expected_revision": 3,
        })
        assert attributes_only.structured_content["metadata"] == {
            "attributes": {"description": "Read for context", "team": "research", "tag": "release"},
            "content_type": content_type,
        }
        assert attributes_only.structured_content["revision"] == 4
    assert filesystem_invocation_mcp.content.put_count == 0


@pytest.mark.asyncio
async def test_node_update_rejects_invalid_metadata_and_structural_values(
    update_validation_mcp: FilesystemMcp, subtests: pytest.Subtests,
) -> None:
    cases: list[dict[str, object]] = [
        {"description": "legacy", "expected_revision": 1},
        {"metadata": None, "expected_revision": 1},
        {"metadata": {}, "expected_revision": 1},
        {"metadata": {"attributes": {}}, "expected_revision": 1},
        {"metadata": {"attributes": None}, "expected_revision": 1},
        {"metadata": {"content_type": None}, "expected_revision": 1},
        {"metadata": {"attributes": {"description": 3}}, "expected_revision": 1},
        {"metadata": {"extra": "unsupported"}, "expected_revision": 1},
        {"metadata": {"attributes": {"description": "x"}}, "expected_revision": 0},
        {"metadata": {"attributes": {"description": "x"}}, "expected_revision": True},
        {"metadata": {"attributes": {"description": "x"}}, "expected_revision": 10_000_000_000_000_000_000},
        {"metadata": {"attributes": {"description": "x"}}},
        {"metadata": {"attributes": {"description": "x"}}, "name": {}, "expected_revision": 1},
        {"metadata": {"attributes": {"description": "x"}}, "parent_id": {}, "expected_revision": 1},
    ]
    filesystem = update_validation_mcp
    caller = filesystem.callers.capture()
    home = await filesystem.services.homes().get_or_provision(caller)
    async with Client(filesystem.server) as client:
        for index, arguments in enumerate(cases):
            with subtests.test(arguments=arguments):
                node = await filesystem.services.creation().create_file(
                    caller, home.id, f"node-{index}", NodeMetadata(content_type=UnspecifiedContentType(), attributes={}),
                )
                result = await client.call_tool(TOOL, {"node_id": str(node.id), **arguments}, raise_on_error=False)
                assert result.is_error
                assert result.content[0].text.startswith("filesystem_invalid_update:")
                stored = await filesystem.services.browsing().get_node(caller, node.id)
                assert stored.revision == 1
                assert stored.metadata.attributes == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["file", "directory"])
@pytest.mark.parametrize("access", ["read_write", "read"])
async def test_node_update_requires_namespace_write_access_even_when_discoverable(
    filesystem_mcp: FilesystemMcp, kind: str, access: Literal["read", "read_write"],
) -> None:
    filesystem = filesystem_mcp
    policy = await shared_namespace(filesystem)
    select_caller(filesystem, "alice", (policy.groups[0].group_id,))
    async with Client(filesystem.server) as client:
        node_id = await create_node(client, str(policy.root_node_id), "node", kind)
    await save_namespace_access(filesystem, policy, access)
    select_caller(filesystem, "bob", (policy.groups[0].group_id,))
    assert TOOL in await listed_tools(filesystem)
    async with Client(filesystem.server) as client:
        result = await client.call_tool(TOOL, {
            "node_id": node_id, "metadata": {"attributes": {"description": "shared"}}, "expected_revision": 1,
        }, raise_on_error=False)
    if access == "read_write":
        assert result.structured_content["metadata"]["attributes"]["description"] == "shared"
    else:
        assert result.is_error


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["file", "directory"])
async def test_combined_rename_move_and_metadata_returns_updated_node(
    filesystem_invocation_mcp: FilesystemMcp, kind: Literal["file", "directory"],
) -> None:
    destination = str((await create_home_node(filesystem_invocation_mcp, "destination", "directory")).id)
    node_id = str((await create_home_node(filesystem_invocation_mcp, "node", kind)).id)
    async with Client(filesystem_invocation_mcp.server) as client:
        arguments = {
            "node_id": node_id, "expected_revision": 1,
            "name": "renamed", "parent_id": destination,
            "metadata": {"attributes": {"description": "Read first"}},
        }
        result = await client.call_tool(TOOL, arguments)
        updated = result.structured_content
        assert (updated["name"], updated["parent_id"], updated["revision"]) == ("renamed", destination, 2)
        assert updated["metadata"]["attributes"] == {"description": "Read first"}
        assert any(isinstance(item, ResourceLink) for item in result.content) == (kind == "file")
    assert filesystem_invocation_mcp.content.put_count == 0



@pytest.mark.asyncio
async def test_root_cannot_be_renamed_or_moved(filesystem_invocation_mcp: FilesystemMcp) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        for patch in ({"name": ""}, {"parent_id": root}):
            result = await client.call_tool(TOOL, {"node_id": root, "expected_revision": 1, **patch}, raise_on_error=False)
            assert result.is_error
        current = await client.call_tool("get_filesystem_node", {"node_id": root})
        assert current.structured_content["revision"] == 1


@pytest.mark.asyncio
async def test_update_hides_committed_node_after_revocation_but_owner_can_verify_commit(
    filesystem_invocation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch,
) -> None:
    filesystem = filesystem_invocation_mcp
    policy = await shared_namespace(filesystem)
    select_caller(filesystem, "alice", (policy.groups[0].group_id,))
    async with Client(filesystem.server) as client:
        node_id = await create_node(client, str(policy.root_node_id), "node", "directory")
    transactions = create_filesystem_transactions(database=filesystem.database)

    class RevokingTransactions:
        @asynccontextmanager
        async def transaction(self) -> AsyncIterator[FilesystemSession]:
            async with transactions.transaction() as session:
                yield session
            await save_namespace_access(filesystem, policy, None)

    updates = NodeUpdateService(VerifiedIdentityResolver(), RevokingTransactions())
    monkeypatch.setattr(filesystem.services, "updates", lambda: updates)
    select_caller(filesystem, "bob", (policy.groups[0].group_id,))
    async with Client(filesystem.server) as client:
        result = await client.call_tool(TOOL, {
            "node_id": node_id, "expected_revision": 1, "name": "private-committed-name",
        }, raise_on_error=False)
        private = (node_id, "private-committed-name", str(policy.id), str(policy.root_node_id), policy.name)
        _assert_private_failure(result, "filesystem_permission_denied", private)
        guidance = ToolFailureMetadata.model_validate(result.meta[RESPONSE_METADATA_KEY]).guidance
        assert guidance.operation_state == "completed"
        denied = await client.call_tool("get_filesystem_node", {"node_id": node_id}, raise_on_error=False)
        _assert_private_failure(denied, "filesystem_permission_denied", private)
    select_caller(filesystem, "alice")
    async with Client(filesystem.server) as client:
        inspected = await client.call_tool("get_filesystem_node", {"node_id": node_id})
        node = inspected.structured_content
        assert node["name"] == "private-committed-name"
        assert node["revision"] == 2
        assert node["permissions"]["can_write"] is True
        assert node["sharing"]["can_share"] is True
        assert node["visible_to"] == {"type": "restricted"}
        assert node["parent_id"] == {}
