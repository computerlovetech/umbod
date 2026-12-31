import asyncio
from typing import Any, Literal
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx2
import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider
from mcp.shared.exceptions import MCPError
from starlette.applications import Starlette

from tests.support.system_settings import save_raw_settings
from tests.support.filesystem.namespaces import namespace_access
from umbod.core.callers import AuthenticationProvenance
from umbod.core.filesystem import AccessGrant, Permission, Principal, PrincipalType
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.filesystem.namespaces import CreateSharedNamespace, SaveSharedNamespace
from umbod.core.filesystem.namespaces.models import SharedNamespaceView
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.system_settings import UpdateMcpFilesystemSettings, create_system_settings_service
from umbod.infrastructure import create_access_control_driver, create_filesystem_namespace_management
from umbod.mcp.connector_scope import reset_request_connector_scope, set_request_connector_scope
from umbod.mcp.filesystem import (
    FILESYSTEM_TOOL_NAMES, CurrentFilesystemCallerCapture, StaticFilesystemGroupClaimFields, register_filesystem_tools,
)
from umbod.mcp.filesystem.discovery import FilesystemToolVisibility, FilesystemVisibilityMiddleware
from umbod.mcp.filesystem.nodes import FILE_RESOURCE_TEMPLATE, file_resource_uri
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools import McpObservedToolRegistrar

from .conftest import FilesystemMcp, caller_snapshot
from .test_browsing import create_node
from .test_tools import METADATA, root_id


def select_caller(filesystem: FilesystemMcp, subject: str, groups: tuple[str, ...] = ()) -> None:
    filesystem.callers.current.set(caller_snapshot(
        subject, "https://issuer", groups, AuthenticationProvenance.UPSTREAM_VERIFIED,
    ))


async def listed_tools(filesystem: FilesystemMcp) -> set[str]:
    async with Client(filesystem.server) as client:
        return {tool.name for tool in await client.list_tools()}


async def listed_templates(filesystem: FilesystemMcp) -> set[str]:
    async with Client(filesystem.server) as client:
        return {str(template.uri_template) for template in await client.list_resource_templates()}


async def private_node(filesystem: FilesystemMcp, kind: str = "file") -> UUID:
    async with Client(filesystem.server) as client:
        return UUID(await create_node(client, await root_id(client), str(uuid4()), kind))


async def shared_namespace(
    filesystem: FilesystemMcp, access: Literal["read", "read_write"] = "read_write",
) -> SharedNamespaceView:
    group_id = str(uuid4())
    await create_group_management(filesystem.database).register_group(RegisterGroup(group_id=group_id))
    management = create_filesystem_namespace_management(database=filesystem.database, issuer="https://issuer")
    created = await management.create(CreateSharedNamespace(
        name="Shared reference", access_changes=[await namespace_access(filesystem.database, group_id, access)],
    ))
    assert isinstance(created, SharedNamespaceView)
    return created


async def save_namespace_access(
    filesystem: FilesystemMcp, namespace: SharedNamespaceView, access: Literal["read", "read_write"] | None,
) -> SharedNamespaceView:
    management = create_filesystem_namespace_management(database=filesystem.database, issuer="https://issuer")
    saved = await management.save(namespace.id, SaveSharedNamespace(
        expected_revision=namespace.revision, name=namespace.name,
        access_changes=[await namespace_access(filesystem.database, namespace.groups[0].group_id, access or "none")],
    ))
    assert isinstance(saved, SharedNamespaceView)
    return saved


async def grant(
    filesystem: FilesystemMcp, node_id: UUID, subject: str, permissions: set[Permission],
    principal_type: PrincipalType = PrincipalType.USER,
) -> None:
    await create_access_control_driver(database=filesystem.database).add_grant(AccessGrant(
        node_id=node_id, principal=Principal(type=principal_type, issuer="https://issuer", id=subject),
        permissions=permissions, recursive=False,
    ))


@pytest.mark.asyncio
async def test_verified_caller_without_a_home_discovers_the_complete_catalogue(filesystem_mcp: FilesystemMcp) -> None:
    select_caller(filesystem_mcp, "new-user")
    assert await listed_tools(filesystem_mcp) == FILESYSTEM_TOOL_NAMES
    assert await listed_templates(filesystem_mcp) == {FILE_RESOURCE_TEMPLATE}


@pytest.mark.asyncio
@pytest.mark.parametrize("provenance", [
    AuthenticationProvenance.LOCAL_TEST, AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED,
    AuthenticationProvenance.LOCAL_SIMULATION, AuthenticationProvenance.LOCAL_SEMANTIC,
])
async def test_unverified_identity_cannot_discover_filesystem_tools(
    filesystem_mcp: FilesystemMcp, provenance: AuthenticationProvenance,
) -> None:
    filesystem_mcp.callers.current.set(caller_snapshot("alice", "https://issuer", (), provenance))
    assert await listed_tools(filesystem_mcp) == set()
    assert await listed_templates(filesystem_mcp) == set()


@pytest.mark.asyncio
async def test_connector_scoped_discovery_excludes_filesystem(filesystem_mcp: FilesystemMcp) -> None:
    token = set_request_connector_scope("connector")
    try:
        assert await listed_tools(filesystem_mcp) == set()
        assert await listed_templates(filesystem_mcp) == set()
    finally:
        reset_request_connector_scope(token)


@pytest.mark.asyncio
async def test_scoped_invocation_does_not_hide_tools_from_concurrent_or_later_requests(
    filesystem_invocation_mcp: FilesystemMcp,
) -> None:
    server = filesystem_invocation_mcp.server
    arguments = {"operation": "home"}

    async def browse_home() -> None:
        async with Client(server) as client:
            assert "filesystem_browse" in {tool.name for tool in await client.list_tools()}
            assert not (await client.call_tool("filesystem_browse", arguments)).is_error

    async with asyncio.TaskGroup() as requests:
        ordinary = requests.create_task(browse_home())
        token = set_request_connector_scope("connector")
        try:
            async with Client(server) as scoped:
                assert await scoped.list_tools() == []
                await ordinary
                denied = await scoped.call_tool("filesystem_browse", arguments, raise_on_error=False)
                assert denied.is_error and "Unknown tool" in denied.content[0].text
        finally:
            reset_request_connector_scope(token)
    await browse_home()


@pytest.mark.asyncio
async def test_discovery_reads_settings_once_without_creating_filesystem_services(
    filesystem_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_session = Mock(wraps=filesystem_mcp.database.read_session)
    monkeypatch.setattr(filesystem_mcp.database, "read_session", read_session)
    forbidden = Mock(side_effect=AssertionError("Discovery constructed a filesystem service"))
    for method in ("browsing", "creation", "content", "deletion", "updates", "uploads", "access", "namespaces", "homes"):
        monkeypatch.setattr(filesystem_mcp.services, method, forbidden)
    assert await listed_tools(filesystem_mcp) == FILESYSTEM_TOOL_NAMES
    read_session.assert_called_once_with()
    forbidden.assert_not_called()


@pytest.mark.asyncio
async def test_toggle_hides_tools_and_denies_cached_calls_and_reads_in_the_same_session(filesystem_mcp: FilesystemMcp) -> None:
    @filesystem_mcp.server.resource("other://values/{value}")
    def unrelated(value: str) -> str:
        return value

    node_id = await private_node(filesystem_mcp)
    settings = create_system_settings_service(filesystem_mcp.database)
    uri = file_resource_uri(node_id)
    async with Client(filesystem_mcp.server) as client:
        assert {tool.name for tool in await client.list_tools()} == FILESYSTEM_TOOL_NAMES
        assert await client.read_resource(uri)
        await settings.set_mcp_filesystem_enabled("administrator", UpdateMcpFilesystemSettings(mcp_filesystem_enabled=False))
        assert await client.list_tools() == []
        assert {template.uri_template for template in await client.list_resource_templates()} == {"other://values/{value}"}
        for name in FILESYSTEM_TOOL_NAMES:
            arguments = {"operation": "home"} if name == "filesystem_browse" else {}
            denied = await client.call_tool(name, arguments, raise_on_error=False)
            assert denied.is_error and "Unknown tool" in denied.content[0].text
        with pytest.raises(MCPError, match="Filesystem access denied"):
            await client.read_resource(uri)
        await settings.set_mcp_filesystem_enabled("administrator", UpdateMcpFilesystemSettings(mcp_filesystem_enabled=True))
        assert {tool.name for tool in await client.list_tools()} == FILESYSTEM_TOOL_NAMES
        assert await client.read_resource(uri)


@pytest.mark.asyncio
async def test_corrupt_mcp_setting_fails_closed(filesystem_mcp: FilesystemMcp) -> None:
    node_id = await private_node(filesystem_mcp)
    await save_raw_settings(filesystem_mcp.database, {"mcp_filesystem_enabled": "true"})
    async with Client(filesystem_mcp.server) as client:
        assert await client.list_tools() == []
        assert await client.list_resource_templates() == []
        assert (await client.call_tool("filesystem_browse", {"operation": "home"}, raise_on_error=False)).is_error
        with pytest.raises(MCPError, match="Filesystem access denied"):
            await client.read_resource(file_resource_uri(node_id))


def http_transport(app: Starlette) -> StreamableHttpTransport:
    transport = httpx2.ASGITransport(app=app)

    def create_client(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=transport, **kwargs)

    return StreamableHttpTransport(
        "http://localhost/mcp", headers={"Authorization": "Bearer accepted"}, httpx_client_factory=create_client,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("subject,permitted", [("alice", True), ("bob", False)])
async def test_http_catalogue_does_not_grant_personal_namespace_access(
    filesystem_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch, subject: str, permitted: bool,
) -> None:
    filesystem = filesystem_mcp
    home = await filesystem.services.homes().get_or_provision(filesystem.callers.current.get())
    provider = GoogleProvider(
        client_id="client", client_secret="secret", base_url="http://localhost",
        jwt_signing_key="filesystem-test-signing-key",
    )
    verify = AsyncMock(return_value=AccessToken(
        token="accepted", client_id="client", scopes=provider.required_scopes,
        claims={"iss": "https://issuer", "sub": subject, "groups": []},
    ))
    monkeypatch.setattr(provider, "verify_token", verify)
    server = FastMCP(auth=provider)
    callers = CurrentFilesystemCallerCapture(server, StaticFilesystemGroupClaimFields("groups"))
    visibility = FilesystemToolVisibility(callers, create_system_settings_service(filesystem.database), VerifiedIdentityResolver())
    server.add_middleware(FilesystemVisibilityMiddleware(visibility))
    register_filesystem_tools(
        McpObservedToolRegistrar(server, Mock(spec=McpInvocationPublisher)),
        callers, filesystem.services, visibility, filesystem.approval,
    )
    app = server.http_app()
    async with app.router.lifespan_context(app), Client(http_transport(app)) as client:
        assert {tool.name for tool in await client.list_tools()} == FILESYSTEM_TOOL_NAMES
        result = await client.call_tool("get_filesystem_node", {"node_id": str(home.id)}, raise_on_error=False)
        assert result.is_error is not permitted
        if not permitted:
            assert "filesystem_permission_denied" in result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("same_node", [True, False])
async def test_file_read_requires_discover_and_read_on_the_same_node(filesystem_mcp: FilesystemMcp, same_node: bool) -> None:
    first = await private_node(filesystem_mcp)
    second = first if same_node else await private_node(filesystem_mcp)
    groups = create_group_management(filesystem_mcp.database)
    for group_id in ("discoverers", "readers"):
        await groups.register_group(RegisterGroup(group_id=group_id))
    await grant(filesystem_mcp, first, "discoverers", {Permission.DISCOVER}, PrincipalType.GROUP)
    await grant(filesystem_mcp, second, "readers", {Permission.READ}, PrincipalType.GROUP)
    select_caller(filesystem_mcp, "bob", ("discoverers", "readers"))
    async with Client(filesystem_mcp.server) as client:
        if same_node:
            assert await client.read_resource(file_resource_uri(first))
        else:
            with pytest.raises(MCPError, match="filesystem_permission_denied"):
                await client.read_resource(file_resource_uri(first))


@pytest.mark.asyncio
async def test_revocation_blocks_cached_target_but_leaves_the_catalogue_intact(filesystem_mcp: FilesystemMcp) -> None:
    node_id = await private_node(filesystem_mcp)
    await grant(filesystem_mcp, node_id, "bob", {Permission.DISCOVER, Permission.READ})
    select_caller(filesystem_mcp, "bob")
    async with Client(filesystem_mcp.server) as client:
        assert await client.read_resource(file_resource_uri(node_id))
        await create_access_control_driver(database=filesystem_mcp.database).remove_grant(
            node_id, Principal(type=PrincipalType.USER, issuer="https://issuer", id="bob"),
        )
        assert {tool.name for tool in await client.list_tools()} == FILESYSTEM_TOOL_NAMES
        with pytest.raises(MCPError, match="filesystem_permission_denied"):
            await client.read_resource(file_resource_uri(node_id))


@pytest.mark.asyncio
async def test_independent_directory_hides_resources_from_namespace_writers_until_shared(filesystem_mcp: FilesystemMcp) -> None:
    namespace = await shared_namespace(filesystem_mcp)
    group = namespace.groups[0].group_id
    select_caller(filesystem_mcp, "alice", (group,))
    async with Client(filesystem_mcp.server) as client:
        created = await client.call_tool("create_filesystem_directory", {
            "parent_id": str(namespace.root_node_id), "name": "protected", "metadata": METADATA, "inheritance": "independent",
        })
        folder = created.structured_content
        assert folder["inheritance"] == "independent"
        assert folder["sharing"] == {"can_share": True, "grants": []}
        child = await create_node(client, folder["id"], "draft", "file")
        uri = file_resource_uri(UUID(child))
        select_caller(filesystem_mcp, "bob", (group,))
        listing = await client.call_tool("list_filesystem_children", {"parent_id": str(namespace.root_node_id)})
        assert listing.structured_content == {"nodes": []}
        with pytest.raises(MCPError, match="filesystem_permission_denied"):
            await client.read_resource(uri)
        select_caller(filesystem_mcp, "alice", (group,))
        await client.call_tool("filesystem_share", {
            "node_id": folder["id"], "group_id": group, "permissions": ["discover", "read"], "recursive": True,
        })
        select_caller(filesystem_mcp, "bob", (group,))
        assert await client.read_resource(uri)
        assert {tool.name for tool in await client.list_tools()} == FILESYSTEM_TOOL_NAMES
        denied = await client.call_tool("create_filesystem_file", {
            "parent_id": folder["id"], "name": "forbidden", "metadata": METADATA,
        }, raise_on_error=False)
        assert denied.is_error
        assert "filesystem_permission_denied" in denied.content[0].text
        await create_node(client, str(namespace.root_node_id), "sibling", "file")


@pytest.mark.asyncio
async def test_old_namespace_root_grants_do_not_leak_descendant_access(filesystem_mcp: FilesystemMcp) -> None:
    async with Client(filesystem_mcp.server) as client:
        parent = await root_id(client)
        child = await create_node(client, parent, "private-file", "file")
        await create_access_control_driver(database=filesystem_mcp.database).add_grant(AccessGrant(
            node_id=UUID(parent), principal=Principal(type=PrincipalType.USER, issuer="https://issuer", id="bob"),
            permissions=set(Permission), recursive=True,
        ))
        select_caller(filesystem_mcp, "bob")
        for node_id in (parent, child):
            denied = await client.call_tool("get_filesystem_node", {"node_id": node_id}, raise_on_error=False)
            assert denied.is_error
        with pytest.raises(MCPError, match="filesystem_permission_denied"):
            await client.read_resource(file_resource_uri(UUID(child)))
