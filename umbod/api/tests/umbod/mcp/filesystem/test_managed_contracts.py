import json
from pathlib import Path
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator

from tests.support.filesystem.managed_grants import ACCESS, ADMIN
from tests.umbod.mcp.agent_session_support import ExposureMode, agent_application
from tests.umbod.mcp.filesystem.conftest import FilesystemMcp, FilesystemState
from tests.umbod.mcp.managed_filesystem_support import METADATA, configure_files, upload
from tests.umbod.mcp.managed_filesystem_support import shared_namespace as create_namespace
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem.access import AccessMetadataService, CallerNodeSummary
from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.filesystem.authorization.managed import FilesystemCaller, ManagedFilesystemCaller
from umbod.core.filesystem.browsing import BrowsingExplorer, ListingLimits, NodeTarget
from umbod.core.filesystem.models import NodeMetadata
from umbod.core.filesystem.namespaces import CreateSharedNamespace, SharedNamespaceView
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService, NamespaceAssignment
from umbod.core.filesystem.updates import NodeChanges
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, ManagedCredential
from umbod.infrastructure import create_filesystem_namespace_management
from umbod.mcp.filesystem.nodes.enrichment import enrich_browse, enrich_children, enrich_nodes


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["deferred", "codemode"])
async def test_gateway_preserves_registered_descriptions_and_inputs(
    tmp_path: Path, filesystem_mcp: FilesystemMcp, mode: ExposureMode,
) -> None:
    expected = {tool.name: tool for tool in await filesystem_mcp.server.local_provider.list_tools()}
    assert len(expected) == 13
    async with agent_application(tmp_path, mode) as host:
        await configure_files(host, GrantTarget(kind="agent", target_id=host.agent_id), enabled=True)
        async with host.mcp_client() as client:
            result = await client.call_tool("search_tools", {"query": "filesystem", "limit": 50})
            matches = {item["tool_name"]: item for item in result.structured_content["matches"]}
            for name, tool in expected.items():
                assert matches[name]["description"] == tool.description
                assert matches[name]["input_schema"] == tool.parameters


@pytest.mark.asyncio
async def test_managed_discovery_publishes_all_browse_targets_and_limits(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as host:
        await configure_files(host, GrantTarget(kind="agent", target_id=host.agent_id), enabled=True)
        async with host.mcp_client() as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            browse = Draft202012Validator(tools["filesystem_browse"].input_schema)
            browse.validate({"operation": "namespaces"})
            shared = {"operation": "shared_with_me"}
            browse.validate(shared)
            browse.validate({**shared, "max_entries": 1000})
            assert not browse.is_valid({**shared, "target": {"type": "node", "node_id": str(uuid4())}})
            for invalid in (0, 1001, True, "1"):
                assert not browse.is_valid({**shared, "max_entries": invalid})
            result = await client.call_tool("filesystem_browse", shared)
            assert result.structured_content == {**shared, "result": {"entries": [], "truncated": False}}
            Draft202012Validator(tools["filesystem_browse"].output_schema).validate(result.structured_content)
            invalid_result = await client.call_tool("filesystem_browse", {**shared, "max_entries": True}, raise_on_error=False)
            assert invalid_result.is_error
            assert "filesystem_invalid_browse" in invalid_result.content[0].text
            assert "max_entries: Use an integer from 1 through 1000" in invalid_result.content[0].text
            browse.validate({"operation": "ls", "target": {"type": "node", "node_id": str(uuid4())}})
            browse.validate({"operation": "home"})
            browse.validate({"operation": "ls", "target": {"type": "root"}})
            browse.validate({"operation": "stat", "target": {"type": "path", "path": "/"}})
            directory = Draft202012Validator(tools["create_filesystem_directory"].input_schema)
            arguments = {"parent_id": str(uuid4()), "name": "shared", "metadata": {"attributes": {}, "content_type": {}}}
            directory.validate(arguments)
            directory.validate({**arguments, "inheritance": "independent"})
            assert "download" in tools["get_filesystem_node"].output_schema["properties"]
            assert "shared_with_me" in tools["filesystem_browse"].description


@pytest.mark.asyncio
async def test_shared_listing_rechecks_explicit_shares_despite_namespace_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with agent_application(tmp_path, "direct") as host:
        namespace = await create_namespace(host)
        target = GrantTarget(kind="agent", target_id=host.agent_id)
        await configure_files(host, target, NamespaceAssignment(namespace_id=namespace.id, access="read_write"), enabled=True)
        async with host.mcp_client() as client:
            file, uri = await upload(client, str(namespace.root_node_id))
            entry = CallerNodeSummary.model_validate({k: v for k, v in file.items() if k not in {"view_url", "sharing"}})
            second = entry.model_copy(update={"id": uuid4(), "name": "second.txt"})
            pages = iter([[entry, second], [entry, second], [entry], []])

            async def current_shares(self: AccessMetadataService, caller: FilesystemCaller) -> list[CallerNodeSummary]:
                return next(pages)

            monkeypatch.setattr(AccessMetadataService, "list_shared_with_me", current_shares)
            page = await client.call_tool("filesystem_browse", {"operation": "shared_with_me", "max_entries": 1})
            assert page.structured_content == {
                "operation": "shared_with_me",
                "result": {"entries": [{**file, "sharing": {"can_share": True, "grants": []}}], "truncated": True},
            }
            assert [str(item.uri) for item in page.content if item.type == "resource_link"] == [uri]
            assert second.name not in str(page.content)
            result = await client.call_tool("filesystem_browse", {"operation": "shared_with_me"}, raise_on_error=False)
            assert result.is_error
            assert "filesystem_permission_denied" in result.content[0].text
            assert result.structured_content is None
            assert uri not in str(result.content)
            assert file["name"] not in str(result.content)


@pytest.mark.asyncio
async def test_managed_rejections_provide_safe_home_guidance_without_disclosing_nodes(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as host:
        await configure_files(host, GrantTarget(kind="agent", target_id=host.agent_id), enabled=True)
        async with host.mcp_client() as client:
            for name, arguments in (
                ("filesystem_browse", {"operation": "stat", "target": {"type": "path", "path": "/missing-private-name"}}),
                ("create_filesystem_file", {"name": "private", "parent_id": str(uuid4()), "metadata": METADATA}),
            ):
                result = await client.call_tool(name, arguments, raise_on_error=False)
                assert result.is_error
                guidance = json.dumps(result.meta) + str(result.content)
                assert "filesystem_permission_denied" in guidance
                assert "missing-private-name" not in guidance
                if name == "create_filesystem_file":
                    assert "operation home" in guidance


@pytest.mark.asyncio
async def test_browse_enrichment_rejects_stale_ancestors_and_moved_entries(filesystem_state: FilesystemState) -> None:
    db, services = filesystem_state.database, filesystem_state.services
    issuer = "https://issuer"
    namespaces = create_filesystem_namespace_management(database=db, issuer=issuer)
    shared = await namespaces.create(CreateSharedNamespace(name="Research"))
    assert isinstance(shared, SharedNamespaceView)
    credentials = create_agent_credential_service(db, ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    issued = await credentials.create(ADMIN, CreateAgent(display_name="Bot", memberships=(), expires_at=NeverExpires.NEVER))
    verified = await credentials.verify_for_public_mcp(issued.token)
    target = GrantTarget(kind="agent", target_id=verified.agent_id)
    credential = ManagedCredential(target, verified.credential_id, verified.audience)
    caller = ManagedFilesystemCaller(credential, DEFAULT_TARGET_REGISTRY, issuer)
    grants = FilesystemGrantManagementService(db, ACCESS, issuer, registry=DEFAULT_TARGET_REGISTRY)
    await grants.replace(
        ADMIN, target, expected_etag=(await grants.read(ADMIN, target)).etag, enabled=True, node_shares_enabled=False,
        direct=(NamespaceAssignment(namespace_id=shared.id, access="read_write"),),
    )
    metadata = NodeMetadata.model_validate(METADATA)
    folder = await services.creation().create_directory(caller, shared.root_node_id, "old", metadata)
    child = await services.creation().create_file(caller, folder.id, "file", metadata)
    listing = await BrowsingExplorer(services.browsing()).list_directory(
        caller, NodeTarget(type="node", node_id=folder.id), ListingLimits(max_entries=5),
    )
    assert len(await enrich_browse(services, caller, listing, listing.entries)) == 2
    rename_child = NodeChanges(name="new").to_core_patch()
    child = await services.updates().update_node(caller, child.id, rename_child, expected_revision=child.revision)
    with pytest.raises(PermissionDenied):
        await enrich_nodes(services, caller, listing.entries)
    with pytest.raises(PermissionDenied):
        await enrich_children(services, caller, folder.id, listing.entries)
    with pytest.raises(PermissionDenied):
        await enrich_browse(services, caller, listing, listing.entries)
    listing = await BrowsingExplorer(services.browsing()).list_directory(
        caller, NodeTarget(type="node", node_id=folder.id), ListingLimits(max_entries=5),
    )
    move = NodeChanges(parent_id=shared.root_node_id).to_core_patch()
    await services.updates().update_node(caller, child.id, move, expected_revision=child.revision)
    with pytest.raises(PermissionDenied):
        await enrich_browse(services, caller, listing, listing.entries)
    with pytest.raises(PermissionDenied):
        await enrich_children(services, caller, folder.id, listing.entries)
    rename = NodeChanges(name="current").to_core_patch()
    await services.updates().update_node(caller, folder.id, rename, expected_revision=folder.revision)
    with pytest.raises(PermissionDenied):
        await enrich_browse(services, caller, listing, ())
