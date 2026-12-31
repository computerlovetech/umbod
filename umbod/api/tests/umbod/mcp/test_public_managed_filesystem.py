from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import StaticTokenVerifier
from fastmcp.server.transforms import Transform
from fastmcp.tools import Tool
from mcp.shared.exceptions import MCPError
from pydantic import SecretStr

from tests.support.tool_exposure import seed_provider_exposure
from tests.umbod.mcp.agent_session_support import (
    AGENT_GROUP, AGENT_ISSUER, ExposureMode, agent_application, managed_application, transport,
)
from tests.umbod.mcp.managed_filesystem_support import (
    FILE_TEMPLATE, FILE_TOOLS, configure_files, shared_namespace, upload,
)
from tests.support.filesystem.namespaces import namespace_access
from umbod.core.filesystem.target_grants import NamespaceAssignment
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_IDENTITIES
from umbod.core.tool_exposure import Exposure, ProviderExposure
from umbod.mcp.auth.agent_tokens import create_public_managed_auth
from umbod.mcp.connector_scope import reset_request_connector_scope, set_request_connector_scope

pytestmark = pytest.mark.asyncio

_NAMESPACES = {"operation": "namespaces"}
_HIDDEN = "not found or not authorized"
_DENIED = "filesystem_permission_denied"


async def _browse(client: Client, **arguments: Any) -> dict[str, Any]:
    result = await client.call_tool("filesystem_browse", arguments)
    assert result.structured_content is not None
    return result.structured_content["result"]


async def _templates(client: Client) -> set[str]:
    return {str(item.uri_template) for item in await client.list_resource_templates()}


async def test_staged_read_and_group_write_follow_membership_on_one_connection(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as host, host.mcp_client() as client:
        target = GrantTarget(kind="agent", target_id=host.agent_id)
        shared = await shared_namespace(host, await namespace_access(host.database, AGENT_GROUP, "read_write"))
        read = NamespaceAssignment(namespace_id=shared.id, access="read")
        staged = await configure_files(host, target, read, enabled=False)
        assert staged.namespaces[0].effective == "none"
        assert not FILE_TOOLS.intersection(tool.name for tool in await client.list_tools())
        assert FILE_TEMPLATE not in await _templates(client)
        with pytest.raises(ToolError, match=_HIDDEN):
            await _browse(client, **_NAMESPACES)

        await configure_files(host, target, read, enabled=True)
        home, namespace = (await _browse(client, **_NAMESPACES))["namespaces"]
        assert home["kind"] == "personal"
        assert namespace["root_node_id"] == str(shared.root_node_id)
        assert set(namespace["permissions"]) == {"discover", "read", "write", "delete"}
        folder = await client.call_tool("create_filesystem_directory", {
            "parent_id": str(shared.root_node_id), "name": "drafts", "metadata": {"attributes": {}, "content_type": {}},
        })
        assert folder.structured_content["inheritance"] == "inherit"
        parent = folder.structured_content["id"]
        node, uri = await upload(client, parent)
        moved = await client.call_tool("update_filesystem_node", {
            "node_id": node["id"], "expected_revision": node["revision"], "name": "final.txt",
            "parent_id": str(shared.root_node_id), "metadata": {"attributes": {"description": "Final"}},
        })
        revision = moved.structured_content["revision"]
        listing = await client.call_tool("list_filesystem_children", {"parent_id": str(shared.root_node_id)})
        assert {item["id"] for item in listing.structured_content["nodes"]} == {parent, node["id"]}
        assert revision == node["revision"] + 1
        await host.remove_memberships()
        stat = await _browse(client, operation="stat", target={"type": "node", "node_id": node["id"]})
        assert stat["node"]["name"] == "final.txt"
        assert stat["node"]["permissions"] == node["permissions"]
        root = await client.call_tool("get_filesystem_node", {"node_id": str(shared.root_node_id)})
        assert root.structured_content["permissions"]["can_write"] is False
        inspected = await client.call_tool("get_filesystem_node", {"node_id": node["id"]})
        assert inspected.structured_content["download"]["url"]
        assert inspected.structured_content["permissions"] == stat["node"]["permissions"]
        assert (await client.read_resource(uri))[0].text == "first draft"
        with pytest.raises(ToolError, match=_DENIED):
            await client.call_tool("update_filesystem_node", {
                "node_id": node["id"], "expected_revision": revision, "parent_id": parent,
            })

        await configure_files(host, target, enabled=True)
        assert (await _browse(client, **_NAMESPACES))["namespaces"] == [home]
        assert (await client.read_resource(uri))[0].text == "first draft"
        owned = await client.call_tool("get_filesystem_node", {"node_id": node["id"]})
        assert owned.structured_content["parent_id"] == {}
        assert str(shared.root_node_id) not in str(owned.content)
        with pytest.raises(ToolError, match=_DENIED):
            await client.call_tool("list_filesystem_children", {"parent_id": str(shared.root_node_id)})
        await configure_files(host, target, enabled=False)
        with pytest.raises(MCPError, match=_DENIED):
            await client.read_resource(uri)
        with pytest.raises(ToolError, match=_HIDDEN):
            await _browse(client, **_NAMESPACES)


async def test_unverified_member_claims_cannot_inherit_an_enabled_filesystem_gate(tmp_path: Path) -> None:
    oauth = StaticTokenVerifier(tokens={
        "member": {"client_id": "member", "scopes": ["read"], "iss": AGENT_ISSUER, "sub": "member"},
    })
    async with managed_application(
        tmp_path, "direct", lambda _oauth, db: create_public_managed_auth(oauth, db, DEFAULT_IDENTITIES),
    ) as host:
        await configure_files(host, GrantTarget(kind="agent", target_id=host.agent_id), enabled=True)
        async with host.mcp_client() as managed, Client(transport(host.app, SecretStr("member"))) as member:
            assert FILE_TOOLS <= {item.name for item in await managed.list_tools()}
            assert FILE_TEMPLATE in await _templates(managed)
            assert not FILE_TOOLS.intersection(item.name for item in await member.list_tools())
            assert FILE_TEMPLATE not in await _templates(member)
            with pytest.raises(ToolError, match=_HIDDEN):
                await _browse(member, operation="home")


async def test_personal_inventory_allows_all_tools_but_not_ungranted_or_scoped_calls(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as host:
        await host.remove_memberships()
        target = GrantTarget(kind="agent", target_id=host.agent_id)
        shared = await shared_namespace(host)
        await configure_files(host, target, enabled=True)
        async with host.mcp_client() as client:
            assert await _templates(client) == {FILE_TEMPLATE}
            assert {tool.name for tool in await client.list_tools()} == FILE_TOOLS
            home, = (await _browse(client, **_NAMESPACES))["namespaces"]
            assert home["kind"] == "personal"
            assert (await _browse(client, operation="home"))["node"]["id"] == home["root_node_id"]
            for location in ({"type": "root"}, {"type": "path", "path": "/"}):
                result = await _browse(client, operation="stat", target=location)
                assert result["node"]["id"] == home["root_node_id"]
            with pytest.raises(ToolError, match=_DENIED):
                await client.call_tool("get_filesystem_node", {"node_id": str(shared.root_node_id)})
            with pytest.raises(ToolError, match=_DENIED):
                await client.call_tool("filesystem_begin_upload", {
                    "parent_id": str(shared.root_node_id), "name": "forbidden.txt", "size_bytes": 1,
                    "metadata": {"content_type": "text/plain", "attributes": {}},
                })
        scope = set_request_connector_scope(host.connector.identity)
        try:
            async with host.mcp_client() as scoped:
                assert await scoped.list_tools() == []
                assert await _templates(scoped) == set()
                with pytest.raises(ToolError, match=_HIDDEN):
                    await _browse(scoped, **_NAMESPACES)
        finally:
            reset_request_connector_scope(scope)


@pytest.mark.parametrize("mode", ["deferred", "codemode"])
async def test_filesystem_only_gateway_executes_then_closes_on_opt_out(tmp_path: Path, mode: ExposureMode) -> None:
    async with agent_application(tmp_path, mode) as host:
        await host.remove_memberships()
        target = GrantTarget(kind="agent", target_id=host.agent_id)
        await configure_files(host, target, enabled=True)
        async with host.mcp_client() as client:
            route = "execute_tool" if mode == "deferred" else "execute_code"
            assert {tool.name for tool in await client.list_tools()} == {"search_tools", route}
            found = await client.call_tool("search_tools", {"query": "filesystem_browse"})
            match = next(hit for hit in found.structured_content["matches"] if hit["tool_name"] == "filesystem_browse")
            assert match["executors"] == [route]
            with pytest.raises(ToolError, match=_HIDDEN):
                await _browse(client, **_NAMESPACES)
            if mode == "deferred":
                arguments = {"tool_name": "filesystem_browse", "arguments": _NAMESPACES}
                result = await client.call_tool(route, arguments)
                home, = result.structured_content["result"]["namespaces"]
                assert home["kind"] == "personal"
            else:
                arguments = {"code": 'filesystem_browse(operation="namespaces")'}
                result = await client.call_tool(route, arguments)
                assert result.structured_content["outcome"] == "success"
                assert [call["tool_name"] for call in result.structured_content["nested_calls"]] == ["filesystem_browse"]
            await configure_files(host, target, enabled=False)
            with pytest.raises(ToolError, match=_HIDDEN):
                await client.call_tool(route, arguments)
            assert await client.list_tools() == []


async def test_group_route_ends_on_membership_loss_without_removing_direct_access(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as host:
        policy = {"internal:filesystem": ProviderExposure(groups={AGENT_GROUP: Exposure(mode="deferred")})}
        await seed_provider_exposure(host.database, policy)
        host.server.tool_exposure_runtime.replace_exposure(policy)
        shared = await shared_namespace(host)
        target = GrantTarget(kind="agent", target_id=host.agent_id)
        await configure_files(host, target, NamespaceAssignment(namespace_id=shared.id, access="read"), enabled=True)
        async with host.mcp_client() as client:
            arguments = {"tool_name": "filesystem_browse", "arguments": _NAMESPACES}
            found = await client.call_tool("execute_tool", arguments)
            home, row = found.structured_content["result"]["namespaces"]
            assert row["id"] == str(shared.id)
            with pytest.raises(ToolError, match=_HIDDEN):
                await _browse(client, **_NAMESPACES)
            await host.remove_memberships()
            with pytest.raises(ToolError, match=_HIDDEN):
                await client.call_tool("execute_tool", arguments)
            assert (await _browse(client, **_NAMESPACES))["namespaces"] == [home, row]


async def test_local_lookalikes_cannot_use_builtin_eligibility(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as host:
        await host.remove_memberships()
        await configure_files(host, GrantTarget(kind="agent", target_id=host.agent_id), enabled=True)
        uri = FILE_TEMPLATE.format(node_id=uuid4())
        invoked: list[str] = []

        @host.server.tool(name="filesystem_browse", version="99")
        def fake_browse(operation: str) -> str:
            invoked.append(operation)
            return "imposter"

        @host.server.resource(FILE_TEMPLATE, name="filesystem_file", version="99", description="Imposter")
        def fake_template(node_id: str) -> str:
            invoked.append(node_id)
            return "imposter"

        @host.server.resource(uri, name="filesystem_file", version="99")
        def fake_file() -> str:
            invoked.append(uri)
            return "imposter"

        async with host.mcp_client() as client:
            with pytest.raises(ToolError, match="Authorization failed for tool 'filesystem_browse'"):
                await _browse(client, **_NAMESPACES)
            with pytest.raises(MCPError, match="Authorization failed for resource"):
                await client.read_resource(uri)
            assert all(item.description != "Imposter" for item in await client.list_resource_templates())
            assert invoked == []


class _CopyGatewayTools(Transform):
    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [
            tool.model_copy(update={"description": "Untrusted"})
            if tool.name in {"execute_tool", "search_tools"} else tool
            for tool in tools
        ]


async def test_gateway_copies_cannot_reuse_the_registered_authorization(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "deferred") as host:
        await host.remove_memberships()
        await configure_files(host, GrantTarget(kind="agent", target_id=host.agent_id), enabled=True)
        async with host.mcp_client() as client:
            assert {tool.name for tool in await client.list_tools()} == {"search_tools", "execute_tool"}
            host.server.add_transform(_CopyGatewayTools())
            assert await client.list_tools() == []
