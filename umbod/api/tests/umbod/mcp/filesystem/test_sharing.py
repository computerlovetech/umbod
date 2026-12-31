import json
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from fastmcp import Client
from jsonschema import ValidationError as SchemaValidationError

from tests.support.fastmcp_applications import CheckedToolSchemas

from umbod.core.callers import AuthenticationProvenance, CallerSnapshot
from umbod.core.filesystem import AccessGrant, Permission, Principal, PrincipalType
from umbod.core.filesystem.models import NodeId
from umbod.core.filesystem.sharing import (
    FilesystemSharing, NodeSharingSummaries, RestrictedNodeSharingSummary,
)
from umbod.core.groups import RegisterGroup, RegisterGroupMetadata, UpdateGroupMetadata
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.identity_directory.models import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.identity_directory.user_models import ScopedUserSearch
from umbod.infrastructure import create_access_control_driver

from .conftest import FilesystemMcp, caller_snapshot
from .test_browsing import create_node
from .test_tools import root_id

VARIANTS = ["ls", "tree", "stat", "get_filesystem_node", "list_filesystem_children"]


def request(variant: str, target: str) -> tuple[str, dict[str, Any]]:
    if variant in {"ls", "tree", "stat"}:
        return "filesystem_browse", {"operation": variant, "target": {"type": "node", "node_id": target}}
    return variant, {"parent_id" if variant == "list_filesystem_children" else "node_id": target}


def returned_nodes(variant: str, data: dict[str, Any]) -> list[dict[str, Any]]:
    if variant == "list_filesystem_children":
        return data["nodes"]
    if variant.startswith("get_"):
        return [data]
    result = data["result"]
    entries = result.get("entries", [])
    return [result["node"], *[entry["node"] if variant == "tree" else entry for entry in entries]]


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", VARIANTS)
async def test_restricted_reads_omit_grants_in_every_read_variant(
    tool_schemas: CheckedToolSchemas,
    filesystem_invocation_mcp: FilesystemMcp, variant: str,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        root = await create_node(client, root, "shared-folder", "directory")
        await create_node(client, root, "visible", "file")
        await create_access_control_driver(database=filesystem_invocation_mcp.database).add_grant(AccessGrant(
            node_id=UUID(root), principal=Principal(type=PrincipalType.USER, issuer="https://issuer", id="bob"),
            permissions={Permission.DISCOVER}, recursive=True,
        ))
        filesystem_invocation_mcp.callers.current.set(caller_snapshot(
            "bob", "https://issuer", ("writers",), AuthenticationProvenance.UPSTREAM_VERIFIED,
        ))
        tool, arguments = request(variant, root)
        result = await client.call_tool(tool, arguments)
        descriptor = next(item for item in await client.list_tools() if item.name == tool)
    tool_schemas.validate(result.structured_content, descriptor.output_schema)
    nodes = returned_nodes(variant, result.structured_content)
    assert all(node["sharing"] == {"can_share": False} for node in nodes)
    for node in nodes:
        assert node["permissions"]["can_discover"] is True
        assert node["permissions"]["can_read"] is False
        assert node["view_url"] == f"https://admin.example/files?node={node['id']}"
        assert any(node["view_url"] in getattr(block, "text", "") for block in result.content)


class RecordingSharing:
    def __init__(self, delegate: FilesystemSharing) -> None:
        self.delegate = delegate
        self.calls: list[tuple[CallerSnapshot, tuple[NodeId, ...]]] = []

    async def summarize_nodes(self, snapshot: CallerSnapshot, node_ids: tuple[NodeId, ...]) -> NodeSharingSummaries:
        self.calls.append((snapshot, node_ids))
        return await self.delegate.summarize_nodes(snapshot, node_ids)


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", VARIANTS)
async def test_all_read_variants_advertise_and_return_required_sharing(
    tool_schemas: CheckedToolSchemas,
    filesystem_invocation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch, variant: str,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        owned = await create_node(client, root, "owned", "directory")
        await create_node(client, owned, "child", "file")
        recorder = RecordingSharing(filesystem_invocation_mcp.services.sharing())
        monkeypatch.setattr(filesystem_invocation_mcp.services, "sharing", lambda: recorder)
        captures = filesystem_invocation_mcp.callers.count
        tool, arguments = request(variant, owned)
        result = await client.call_tool(tool, arguments)
        descriptor = next(item for item in await client.list_tools() if item.name == tool)
    tool_schemas.validate(result.structured_content, descriptor.output_schema)
    nodes = returned_nodes(variant, result.structured_content)
    incomplete = deepcopy(result.structured_content)
    returned_nodes(variant, incomplete)[0].pop("sharing")
    with pytest.raises(SchemaValidationError):
        tool_schemas.validate(incomplete, descriptor.output_schema)
    invalid_restricted = deepcopy(result.structured_content)
    returned_nodes(variant, invalid_restricted)[0]["sharing"] = {"can_share": False, "grants": []}
    with pytest.raises(SchemaValidationError):
        tool_schemas.validate(invalid_restricted, descriptor.output_schema)
    for node in nodes:
        assert node["sharing"] == ({"can_share": False} if node["id"] == root else {"can_share": True, "grants": []})
    assert filesystem_invocation_mcp.callers.count == captures + 1
    assert recorder.calls == [(filesystem_invocation_mcp.callers.current.get(), tuple(UUID(node["id"]) for node in nodes))]
    if variant in {"ls", "tree", "stat"}:
        assert "no manageable direct grants" in result.content[0].text
        assert "sharing" not in result.structured_content["result"]["breadcrumbs"]


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["ls", "tree"])
async def test_sharing_batch_contains_only_returned_nodes_after_limits_and_visibility(
    filesystem_invocation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch, variant: str,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        filesystem_invocation_mcp.callers.current.set(caller_snapshot(
            "bob", "https://issuer", (), AuthenticationProvenance.UPSTREAM_VERIFIED,
        ))
        root = await create_node(client, await root_id(client), "shared-folder", "directory")
        await create_node(client, root, "hidden", "file")
        await create_access_control_driver(database=filesystem_invocation_mcp.database).add_grant(AccessGrant(
            node_id=UUID(root), principal=Principal(type=PrincipalType.USER, issuer="https://issuer", id="alice"),
            permissions={Permission.DISCOVER, Permission.WRITE}, recursive=False,
        ))
        filesystem_invocation_mcp.callers.current.set(caller_snapshot(
            "alice", "https://issuer", (), AuthenticationProvenance.UPSTREAM_VERIFIED,
        ))
        first = await create_node(client, root, "a", "directory")
        await create_node(client, first, "beyond-depth", "file")
        await create_node(client, root, "limited-away", "file")
        recorder = RecordingSharing(filesystem_invocation_mcp.services.sharing())
        monkeypatch.setattr(filesystem_invocation_mcp.services, "sharing", lambda: recorder)
        tool, arguments = request(variant, root)
        arguments["max_entries"] = 1
        if variant == "tree":
            arguments["depth"] = 1
        captures = filesystem_invocation_mcp.callers.count
        result = await client.call_tool(tool, arguments)
    assert filesystem_invocation_mcp.callers.count == captures + 1
    assert recorder.calls == [(filesystem_invocation_mcp.callers.current.get(), (UUID(first),))]
    assert [node["sharing"] for node in returned_nodes(variant, result.structured_content)] == [
        {"can_share": False}, {"can_share": True, "grants": []},
    ]
    assert "sharing unavailable" in result.content[0].text
    assert "no manageable direct grants" in result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", VARIANTS)
async def test_read_sharing_projects_current_exact_recipients_and_protects_other_grants(
    tool_schemas: CheckedToolSchemas,
    filesystem_invocation_mcp: FilesystemMcp, variant: str,
) -> None:
    identifier = ' Team/"\n '
    label = 'Current "label"\nnext'
    groups = create_group_management(database=filesystem_invocation_mcp.database)
    await groups.register_group(RegisterGroup(group_id="recursive"))
    await groups.register_group_metadata(RegisterGroupMetadata(group_id=identifier, label="Old", description="hidden"))
    await groups.update_group_metadata(identifier, UpdateGroupMetadata(label=label, description="hidden", expected_revision=1))
    directory = DatabaseIdentityDirectory(filesystem_invocation_mcp.database)
    await directory.observe(IdentityObservation(
        issuer="https://issuer", subject="bob", claim="groups", groups=(), name='Bob "Reader"',
        email="", email_verification="unknown", observed_at=datetime.now(timezone.utc),
    ))
    users = await directory.search_user_names(ScopedUserSearch(issuer="https://issuer", query="Bob", limit=50, excluded_subjects=frozenset()))
    user_id = users.users[0].user_id
    policies = create_access_control_driver(database=filesystem_invocation_mcp.database)
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        owned = await create_node(client, root, "owned", "directory")
        target = owned
        if variant == "list_filesystem_children":
            target_node = await create_node(client, owned, "child", "file")
        else:
            target_node = target
        for issuer, recursive in [("https://issuer", False), ("foreign", False)]:
            await policies.add_grant(AccessGrant(
                node_id=UUID(target_node), principal=Principal(type=PrincipalType.GROUP, issuer=issuer, id=identifier),
                permissions={Permission.READ, Permission.DISCOVER}, recursive=recursive,
            ))
        await policies.add_grant(AccessGrant(
            node_id=UUID(target_node), principal=Principal(type=PrincipalType.GROUP, issuer="https://issuer", id="recursive"),
            permissions={Permission.READ}, recursive=True,
        ))
        await policies.add_grant(AccessGrant(
            node_id=UUID(target_node), principal=Principal(type=PrincipalType.USER, issuer="https://issuer", id="bob"),
            permissions={Permission.READ}, recursive=False,
        ))
        tool, arguments = request(variant, target)
        result = await client.call_tool(tool, arguments)
        descriptor = next(item for item in await client.list_tools() if item.name == tool)
    tool_schemas.validate(result.structured_content, descriptor.output_schema)
    nodes = returned_nodes(variant, result.structured_content)
    node = next(node for node in nodes if node["id"] == target_node)
    expected_grants = [{
        "recipient": {"type": "group", "group_id": identifier, "label": label},
        "permissions": ["discover", "read"], "recursive": False,
    }, {
        "recipient": {"type": "group", "group_id": "recursive", "label": "recursive"},
        "permissions": ["read"], "recursive": True,
    }]
    expected_grants.append({
        "recipient": {"type": "user", "user_id": user_id, "label": 'Bob "Reader"'},
        "permissions": ["read"], "recursive": False,
    })
    assert node["sharing"] == {"can_share": True, "grants": expected_grants}
    if variant in {"ls", "tree", "stat"}:
        text = result.content[0].text
        assert json.dumps(label) in text
        assert json.dumps(identifier) in text
        assert json.dumps('Bob "Reader"') in text
        assert user_id in text
        assert '"issuer":"foreign"' not in text
        assert '"recursive":true' in text


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "mismatched", "duplicate", "error"])
async def test_incomplete_or_failed_sharing_is_sanitized_not_restricted(
    filesystem_invocation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        owned = await create_node(client, await root_id(client), "owned", "directory")
        summary = RestrictedNodeSharingSummary(node_id=UUID(owned) if failure == "duplicate" else uuid4(), can_share=False)
        sharing = Mock(spec=FilesystemSharing)
        sharing.summarize_nodes = AsyncMock(
            return_value=NodeSharingSummaries(nodes=() if failure == "missing" else (summary, summary) if failure == "duplicate" else (summary,)),
            side_effect=RuntimeError("secret policy") if failure == "error" else None,
        )
        monkeypatch.setattr(filesystem_invocation_mcp.services, "sharing", lambda: sharing)
        tool, arguments = request("stat", owned)
        result = await client.call_tool(tool, arguments, raise_on_error=False)
    sharing.summarize_nodes.assert_awaited_once_with(filesystem_invocation_mcp.callers.current.get(), (UUID(owned),))
    assert result.is_error
    assert result.content[0].text == "filesystem_operation_failed: Filesystem operation failed."
    assert result.structured_content is None


@pytest.mark.asyncio
async def test_empty_legacy_children_skips_sharing_batch(filesystem_invocation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        recorder = RecordingSharing(filesystem_invocation_mcp.services.sharing())
        monkeypatch.setattr(filesystem_invocation_mcp.services, "sharing", lambda: recorder)
        result = await client.call_tool("list_filesystem_children", {"parent_id": root})
    assert result.structured_content == {"nodes": []}
    assert recorder.calls == []


@pytest.mark.asyncio
async def test_legacy_children_deduplicates_batch_in_first_order_and_preserves_node_order(
    filesystem_invocation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        first = await create_node(client, root, "first", "file")
        second = await create_node(client, root, "second", "file")
        browsing = filesystem_invocation_mcp.services.browsing()
        caller = filesystem_invocation_mcp.callers.current.get()
        first_node = await browsing.get_node(caller, UUID(first))
        second_node = await browsing.get_node(caller, UUID(second))
        monkeypatch.setattr(browsing, "list_children", AsyncMock(return_value=[first_node, second_node, first_node]))
        monkeypatch.setattr(filesystem_invocation_mcp.services, "browsing", lambda: browsing)
        sharing = filesystem_invocation_mcp.services.sharing()
        summaries = await sharing.summarize_nodes(caller, (UUID(second), UUID(first)))
        summarize = AsyncMock(return_value=summaries)
        monkeypatch.setattr(sharing, "summarize_nodes", summarize)
        monkeypatch.setattr(filesystem_invocation_mcp.services, "sharing", lambda: sharing)
        result = await client.call_tool("list_filesystem_children", {"parent_id": root})
    summarize.assert_awaited_once_with(caller, (UUID(first), UUID(second)))
    assert [node["id"] for node in result.structured_content["nodes"]] == [first, second, first]
    assert all(node["sharing"] == {"can_share": True, "grants": []} for node in result.structured_content["nodes"])
