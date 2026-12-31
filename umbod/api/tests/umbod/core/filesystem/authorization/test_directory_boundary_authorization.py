from unittest.mock import create_autospec
from uuid import uuid4

import pytest

from tests.support.filesystem.namespaces import namespace_access
from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem import AccessGrant, MissingNode, Node, NodeId, NodeKind, Ownership, Permission, Principal, PrincipalType, RootParent
from umbod.core.filesystem.authorization import PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.authorization.discovery import EffectivePermissionEvaluator
from umbod.core.filesystem.authorization.service import resolved_permissions
from umbod.core.filesystem.models import DirectoryInheritance
from umbod.core.filesystem.namespace import ROOT_ID
from umbod.core.filesystem.namespaces import CreateSharedNamespace
from umbod.core.groups.models import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.filesystem.ports import NodeReader
from umbod.core.filesystem.stores import DatabaseFilesystemAuthorizationReader
from umbod.infrastructure import create_filesystem_browsing, create_filesystem_explorer, create_filesystem_namespace_management
from tests.support.filesystem.namespaces import personal_directory
from tests.umbod.core.filesystem.test_authorized_content import ContentContext, caller, metadata
from tests.umbod.core.filesystem.test_authorized_content import content_context as content_context
from tests.umbod.core.filesystem.test_effective_permissions import principal
from tests.umbod.core.filesystem.test_verified_identity import snapshot


async def assert_parity(context: ContentContext, actor: CallerSnapshot, expected: dict[NodeId, set[Permission]]) -> None:
    facts = await DatabaseFilesystemAuthorizationReader(context.database).read()
    identity = await VerifiedIdentityResolver().resolve(actor)
    for node_id, permissions in expected.items():
        assert await resolved_permissions(identity, node_id, context.namespace, context.policies) == permissions
    for order in (expected, reversed(expected)):
        evaluator = EffectivePermissionEvaluator(
            identity.principals, facts.nodes, facts.ownerships, facts.grants, facts.namespaces,
        )
        for node_id in order:
            assert evaluator.permissions(node_id) == expected[node_id]


@pytest.mark.asyncio
async def test_nearest_boundary_resets_namespace_and_recursive_grants_in_both_orders(content_context: ContentContext) -> None:
    context = content_context
    actor = snapshot("bob", "issuer", ("team", "editors"))
    outer = await context.creation.create_directory(caller(), context.root_id, "outer", metadata())
    folder = await context.creation.create_directory(caller(), outer.id, "folder", metadata())
    file = await context.creation.create_file(caller(), folder.id, "file", metadata())
    nested = await context.creation.create_directory_with_inheritance(caller(), folder.id, "nested", metadata(), DirectoryInheritance.INDEPENDENT)
    owned = await context.creation.create_file(caller(), nested.id, "owned", metadata())
    await context.policies.set_owner(Ownership(node_id=owned.id, owner=principal("bob")))
    await create_group_management(context.database).register_group(RegisterGroup(group_id="editors"))
    group = Principal(type=PrincipalType.GROUP, issuer="issuer", id="editors")
    for recipient in (principal("bob"), group):
        await context.policies.add_grant(AccessGrant(node_id=outer.id, principal=recipient, permissions=set(Permission), recursive=True))
    await context.policies.set_inheritance(folder.id, DirectoryInheritance.INDEPENDENT)
    expected = {outer.id: set(Permission), folder.id: set(), file.id: set(), nested.id: set(), owned.id: set(Permission)}
    await assert_parity(context, actor, expected)
    read = {Permission.READ, Permission.DISCOVER}
    await context.policies.add_grant(AccessGrant(node_id=folder.id, principal=group, permissions=read, recursive=True))
    await context.policies.add_grant(AccessGrant(node_id=folder.id, principal=principal("bob"), permissions={Permission.SHARE}, recursive=False))
    expected.update({folder.id: read | {Permission.SHARE}, file.id: read})
    await assert_parity(context, actor, expected)
    await context.policies.set_inheritance(folder.id, DirectoryInheritance.INHERIT)
    expected.update({folder.id: set(Permission), file.id: set(Permission)})
    await assert_parity(context, actor, expected)


@pytest.mark.asyncio
async def test_direct_grant_below_hidden_boundary_redacts_parent_until_discoverable(content_context: ContentContext) -> None:
    context = content_context
    boundary = await context.creation.create_directory_with_inheritance(caller(), context.root_id, "private", metadata(), DirectoryInheritance.INDEPENDENT)
    leaf = await context.creation.create_file(caller(), boundary.id, "leaf", metadata())
    resolver = VerifiedIdentityResolver()
    explorer = create_filesystem_explorer(database=context.database, resolver=resolver)
    browsing = create_filesystem_browsing(database=context.database, resolver=resolver)
    reader = snapshot("bob", "issuer", ("team",))
    await context.policies.add_grant(AccessGrant(
        node_id=leaf.id, principal=principal("bob"), permissions={Permission.DISCOVER, Permission.READ}, recursive=False,
    ))
    assert not (await explorer.browse_node(reader, context.root_id)).entries
    result = await explorer.browse_node(reader, leaf.id)
    assert not result.breadcrumbs.complete
    assert [item.id for item in result.breadcrumbs.items] == [leaf.id]
    assert str(boundary.id) not in result.model_dump_json()
    assert isinstance((await browsing.get_node(reader, leaf.id)).parent_id, RootParent)
    assert not result.capabilities[0].rename and not result.capabilities[0].delete
    await context.policies.add_grant(AccessGrant(
        node_id=boundary.id, principal=principal("bob"), permissions={Permission.DISCOVER}, recursive=False,
    ))
    result = await explorer.browse_node(reader, leaf.id)
    assert result.breadcrumbs.complete
    assert [item.id for item in result.breadcrumbs.items] == [context.root_id, boundary.id, leaf.id]
    await context.policies.remove_grant(leaf.id, principal("bob"))
    with pytest.raises(PermissionDenied):
        await explorer.browse_node(reader, leaf.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("corruption", ["missing", "cycle", "file"])
async def test_broken_lineage_above_boundary_denies_exact_owner(content_context: ContentContext, corruption: str) -> None:
    context = content_context
    parent = await context.creation.create_directory(caller(), context.root_id, "parent", metadata())
    folder = await context.creation.create_directory_with_inheritance(caller(), parent.id, "folder", metadata(), DirectoryInheritance.INDEPENDENT)
    facts = await DatabaseFilesystemAuthorizationReader(context.database).read()
    updates = {"missing": {"parent_id": uuid4()}, "cycle": {"parent_id": folder.id}, "file": {"kind": NodeKind.FILE}}
    nodes = tuple(node.model_copy(update=updates[corruption]) if node.node_id == parent.id else node for node in facts.nodes)
    identity = await VerifiedIdentityResolver().resolve(caller())
    evaluator = EffectivePermissionEvaluator(identity.principals, nodes, facts.ownerships, facts.grants, facts.namespaces)
    assert not evaluator.permissions(folder.id)

    async def get_node(node_id: NodeId) -> Node:
        if node_id == updates["missing"]["parent_id"]:
            raise MissingNode()
        node = await context.namespace.get_node(node_id)
        return node.model_copy(update=updates[corruption]) if node_id == parent.id else node

    reader = create_autospec(NodeReader, instance=True, spec_set=True)
    reader.get_node.side_effect = get_node
    assert not await resolved_permissions(identity, folder.id, reader, context.policies)


@pytest.mark.asyncio
@pytest.mark.parametrize("unsupported", ["anchor", "container", "shared-root", "personal-root", "personal-folder", "file"])
async def test_invalid_boundary_denies_point_snapshot_and_browse_even_for_owners(
    content_context: ContentContext, unsupported: str,
) -> None:
    context = content_context
    personal = await personal_directory(context.database, caller())
    shared = await context.namespace.get_node(context.root_id)
    root_id = personal.id if unsupported.startswith("personal") else shared.id
    folder = await context.creation.create_directory(caller(), root_id, "folder", metadata())
    leaf = await context.creation.create_file(caller(), folder.id, "leaf", metadata())
    marker = {
        "anchor": ROOT_ID, "container": shared.parent_id, "shared-root": shared.id,
        "personal-root": personal.id, "personal-folder": folder.id, "file": leaf.id,
    }[unsupported]
    assert not isinstance(marker, RootParent)
    resolver = VerifiedIdentityResolver()
    identity = await resolver.resolve(caller())
    explorer = create_filesystem_explorer(database=context.database, resolver=resolver)
    assert (await explorer.browse_node(caller(), leaf.id)).node.id == leaf.id
    await context.policies.set_inheritance(marker, DirectoryInheritance.INDEPENDENT)
    facts = await DatabaseFilesystemAuthorizationReader(context.database).read()
    evaluator = EffectivePermissionEvaluator(identity.principals, facts.nodes, facts.ownerships, facts.grants, facts.namespaces)
    for target in {marker, leaf.id}:
        assert not await resolved_permissions(identity, target, context.namespace, context.policies)
        assert not evaluator.permissions(target)
        with pytest.raises(PermissionDenied):
            await explorer.browse_node(caller(), target)
    if unsupported == "file":
        assert not (await explorer.browse_node(caller(), folder.id)).entries


@pytest.mark.asyncio
async def test_three_owners_and_overlapping_writer_groups_have_only_local_tree_rights(content_context: ContentContext) -> None:
    context = content_context
    groups = ("team", "editors")
    await create_group_management(context.database).register_group(RegisterGroup(group_id="editors"))
    namespace = await create_filesystem_namespace_management(database=context.database, issuer="issuer").create(
        CreateSharedNamespace(name="Team folders", access_changes=[await namespace_access(context.database, g, "read_write") for g in groups]),
    )
    parent = await context.creation.create_directory(caller(), namespace.root_node_id, "ordinary", metadata())
    members = {"alice": ("team",), "bob": ("editors",), "carol": groups}
    read = {Permission.DISCOVER, Permission.READ}
    owners = {}
    for name, memberships in members.items():
        actor = snapshot(name, "issuer", memberships)
        folder = await context.creation.create_directory_with_inheritance(
            actor, parent.id, name, metadata(), DirectoryInheritance.INDEPENDENT,
        )
        for group in groups:
            recipient = Principal(type=PrincipalType.GROUP, issuer="issuer", id=group)
            await context.policies.add_grant(AccessGrant(node_id=folder.id, principal=recipient, permissions=read, recursive=True))
        nested = await context.creation.create_directory(actor, folder.id, "nested", metadata())
        file = await context.creation.create_file(actor, nested.id, "file", metadata())
        owners.update({node.id: name for node in (folder, nested, file)})
    for name, memberships in members.items():
        expected = {node: set(Permission) if name == owner else read for node, owner in owners.items()}
        await assert_parity(context, snapshot(name, "issuer", memberships), expected)
    await assert_parity(context, snapshot("outsider", "issuer", ()), {node: set() for node in owners})
