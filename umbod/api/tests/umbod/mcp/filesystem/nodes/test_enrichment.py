from unittest.mock import AsyncMock

import pytest

from tests.support.filesystem.managed_grants import ACCESS, ADMIN
from tests.umbod.mcp.filesystem.conftest import FilesystemState, create_home_node
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.filesystem.browsing import BrowsingExplorer, NodeTarget
from umbod.core.filesystem.models import AccessGrant, Permission, Principal, PrincipalType
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService
from umbod.core.filesystem.updates import NodeChanges
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, ManagedCredential
from umbod.infrastructure import create_access_control_driver
from umbod.mcp.filesystem.nodes.enrichment import enrich_browse, enrich_nodes


@pytest.mark.asyncio
async def test_user_projection_rejects_stale_visible_breadcrumb_and_revision(filesystem_state: FilesystemState) -> None:
    services = filesystem_state.services
    caller = filesystem_state.callers.current.get()
    folder = await create_home_node(filesystem_state, "folder", "directory")
    leaf = await services.creation().create_file(caller, folder.id, "leaf", folder.metadata)
    inspection = await BrowsingExplorer(services.browsing()).inspect_node(caller, NodeTarget(type="node", node_id=leaf.id))
    [current] = await enrich_browse(services, caller, inspection, ())
    assert current.id == leaf.id
    await services.updates().update_node(
        caller, folder.id, NodeChanges(name="renamed").to_core_patch(), expected_revision=folder.revision,
    )
    with pytest.raises(PermissionDenied):
        await enrich_browse(services, caller, inspection, ())
    with pytest.raises(PermissionDenied):
        await enrich_nodes(services, caller, [folder])


async def _managed_caller(filesystem_state: FilesystemState) -> ManagedFilesystemCaller:
    database = filesystem_state.database
    credentials = create_agent_credential_service(database, ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    issued = await credentials.create(ADMIN, CreateAgent(display_name="Bot", memberships=(), expires_at=NeverExpires.NEVER))
    verified = await credentials.verify_for_public_mcp(issued.token)
    registry = DEFAULT_TARGET_REGISTRY
    target = registry.target("agent", verified.agent_id)
    caller = ManagedFilesystemCaller(ManagedCredential(target, verified.credential_id, verified.audience), registry, "https://issuer")
    grants = FilesystemGrantManagementService(database, ACCESS, caller.issuer, registry=registry)
    await grants.replace(
        ADMIN, target, expected_etag=(await grants.read(ADMIN, target)).etag,
        enabled=True, node_shares_enabled=False, direct=(),
    )
    return caller


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [False, True], ids=["user", "managed"])
async def test_projection_summarizes_only_shareable_nodes_and_links_every_visible_node(
    filesystem_state: FilesystemState, monkeypatch: pytest.MonkeyPatch, managed: bool,
) -> None:
    services = filesystem_state.services
    database = filesystem_state.database
    caller = await _managed_caller(filesystem_state) if managed else filesystem_state.callers.current.get()
    provisioned = await services.homes().get_or_provision(caller)
    home = await services.browsing().get_node(caller, provisioned.id)
    child = await services.creation().create_file(caller, home.id, "file", home.metadata)
    await create_access_control_driver(database=database).add_grant(AccessGrant(
        node_id=child.id, principal=Principal(type=PrincipalType.GROUP, issuer="https://issuer", id="writers"),
        permissions={Permission.DISCOVER}, recursive=False,
    ))
    sharing = services.sharing()
    summarize = AsyncMock(wraps=sharing.summarize_nodes)
    monkeypatch.setattr(sharing, "summarize_nodes", summarize)
    monkeypatch.setattr(services, "sharing", lambda: sharing)
    [root] = await enrich_nodes(services, caller, [home])
    assert not root.sharing.can_share
    summarize.assert_not_awaited()
    nodes = await enrich_nodes(services, caller, [home, child, child])
    summarize.assert_awaited_once_with(caller, (child.id,))
    assert nodes[0] == root
    assert nodes[1] == nodes[2] and nodes[1].id == child.id
    assert nodes[1].permissions.can_delete and nodes[1].sharing.can_share
    assert nodes[1].sharing.grants[0].recipient.group_id == "writers"
    assert all(node.view_url == f"https://admin.example/files?node={node.id}" for node in nodes)
