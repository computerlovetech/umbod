import pytest
import pytest_asyncio

from tests.support.filesystem.namespaces import personal_directory
from tests.umbod.core.filesystem.test_creation_acceptance import CreationContext, metadata
from tests.umbod.core.filesystem.test_creation_acceptance import creation_context as creation_context
from tests.umbod.core.filesystem.test_incoming_share_reads import IncomingShareReadAudit
from tests.umbod.core.filesystem.test_managed_operations import writer as writer
from tests.umbod.core.filesystem.test_verified_identity import snapshot
from tests.umbod.rest.user_catalogue.query_budget_support import QueryCounts
from umbod.core.filesystem import AccessGrant, NodeId, Permission
from umbod.core.filesystem.authorization import PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.filesystem.browsing import BrowsingExplorer, ListingLimits, NodeTarget, TreeLimits
from umbod.core.filesystem.models import DirectoryInheritance, RootParent, managed_principal
from umbod.core.filesystem.activation import replace_activation
from umbod.core.persistence import TransactionMode
from umbod.infrastructure import create_filesystem_access, create_filesystem_browsing


pytestmark = pytest.mark.asyncio
_OWNER = snapshot("alice", "issuer", ("team",))
_RESOLVER = VerifiedIdentityResolver()


@pytest_asyncio.fixture
async def recipient(creation_context: CreationContext, writer: ManagedFilesystemCaller) -> ManagedFilesystemCaller:
    async with creation_context.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await replace_activation(
            session, writer.credential.target, previous=(True, False),
            enabled=True, node_shares_enabled=True, registry=writer.registry,
        )
    return writer


async def _share(
    context: CreationContext, recipient: ManagedFilesystemCaller, node_id: NodeId, *, recursive: bool,
) -> None:
    await context.policies.add_grant(AccessGrant(
        node_id=node_id, principal=managed_principal(recipient.credential.target, recipient.issuer),
        permissions={Permission.DISCOVER, Permission.READ}, recursive=recursive,
    ))


async def test_personal_share_redacts_the_same_hidden_parent_in_all_views(
    creation_context: CreationContext, recipient: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    home = await personal_directory(context.database, _OWNER)
    hidden = await context.creation.create_directory(_OWNER, home.id, "secret", metadata())
    file = await context.creation.create_file(_OWNER, hidden.id, "file", metadata())
    await _share(context, recipient, file.id, recursive=False)
    access = create_filesystem_access(database=context.database, resolver=_RESOLVER)
    browsing = create_filesystem_browsing(database=context.database, resolver=_RESOLVER)

    [anchor] = await access.list_shared_with_me(recipient)
    assert anchor.id == file.id and isinstance(anchor.parent_id, RootParent)
    assert anchor.visible_to.type == "restricted"
    assert anchor.permissions.can_read and not anchor.permissions.can_write
    assert await access.enrich_nodes(recipient, [file]) == [anchor]
    inspection = await BrowsingExplorer(browsing).inspect_node(recipient, NodeTarget(type="node", node_id=file.id))
    assert isinstance(inspection.node.parent_id, RootParent)
    assert not inspection.breadcrumbs.complete
    assert [item.id for item in inspection.breadcrumbs.items] == [file.id]
    with pytest.raises(PermissionDenied):
        await browsing.get_node(recipient, hidden.id)
    await context.policies.remove_grant(file.id, managed_principal(recipient.credential.target, recipient.issuer))
    assert await access.list_shared_with_me(recipient) == []
    with pytest.raises(PermissionDenied):
        await access.enrich_nodes(recipient, [anchor])


async def test_exact_folder_filters_before_limits_and_expands_explicit_independent_subtree(
    creation_context: CreationContext, recipient: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    hidden = await context.creation.create_directory_with_inheritance(
        _OWNER, context.root_id, "private", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    folder = await context.creation.create_directory(_OWNER, hidden.id, "z", metadata())
    await _share(context, recipient, folder.id, recursive=False)
    await context.creation.create_directory(_OWNER, folder.id, "a", metadata())
    visible = await context.creation.create_directory_with_inheritance(
        _OWNER, folder.id, "b", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    await _share(context, recipient, visible.id, recursive=True)
    leaf = await context.creation.create_file(_OWNER, visible.id, "leaf", metadata())
    await context.creation.create_directory_with_inheritance(
        _OWNER, visible.id, "hidden", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    explorer = BrowsingExplorer(create_filesystem_browsing(database=context.database, resolver=_RESOLVER))
    target = NodeTarget(type="node", node_id=folder.id)
    listing = await explorer.list_directory(recipient, target, ListingLimits(max_entries=1))
    assert listing.entries == [visible] and not listing.truncated
    tree = await explorer.read_tree(recipient, target, TreeLimits(depth=3, max_entries=2))
    assert [entry.node for entry in tree.entries] == [visible, leaf]
    assert tree.expansion == "expanded"
    path = await explorer.inspect_node(recipient, NodeTarget(type="node", node_id=leaf.id))
    assert not path.breadcrumbs.complete
    assert [item.id for item in path.breadcrumbs.items] == [folder.id, visible.id, leaf.id]
    access = create_filesystem_access(database=context.database, resolver=_RESOLVER)
    assert [node.id for node in await access.list_shared_with_me(recipient)] == [visible.id, folder.id]


async def test_removing_an_anchor_preserves_namespace_visibility_but_not_incoming_share(
    creation_context: CreationContext, recipient: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    file = await context.creation.create_file(_OWNER, context.root_id, "file", metadata())
    await _share(context, recipient, file.id, recursive=False)
    access = create_filesystem_access(database=context.database, resolver=_RESOLVER)
    [anchor] = await access.list_shared_with_me(recipient)
    assert anchor.visible_to.type == "namespace" and anchor.parent_id == context.root_id
    await context.policies.remove_grant(file.id, managed_principal(recipient.credential.target, recipient.issuer))
    assert await access.list_shared_with_me(recipient) == []
    assert await access.enrich_nodes(recipient, [file]) == [anchor]


async def test_equal_names_sort_by_id_and_disabling_item_access_skips_acl_inventory(
    creation_context: CreationContext, recipient: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    folder = await context.creation.create_directory(_OWNER, context.root_id, "folder", metadata())
    first = await context.creation.create_file(_OWNER, folder.id, "same", metadata())
    second = await context.creation.create_file(_OWNER, context.root_id, "same", metadata())
    expected = sorted((first.id, second.id))
    for node_id in reversed(expected):
        await _share(context, recipient, node_id, recursive=False)
    counts = QueryCounts()
    access = create_filesystem_access(database=IncomingShareReadAudit(context.database, counts), resolver=_RESOLVER)
    assert [item.id for item in await access.list_shared_with_me(recipient)] == expected
    async with context.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await replace_activation(
            session, recipient.credential.target, previous=(True, True),
            enabled=True, node_shares_enabled=False, registry=recipient.registry,
        )
    counts.reset()
    assert await access.list_shared_with_me(recipient) == []
    assert counts.reads["filesystem_grants"] == 0


async def test_item_switch_off_still_lists_owned_independent_directories_in_one_batch(
    creation_context: CreationContext, writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    await context.creation.create_directory_with_inheritance(
        _OWNER, context.root_id, "hidden", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    counts = QueryCounts()
    database = IncomingShareReadAudit(context.database, counts)
    browsing = create_filesystem_browsing(database=database, resolver=_RESOLVER)
    budgets = []
    owned = set()
    for index in range(40):
        directory = await context.creation.create_directory_with_inheritance(
            writer, context.root_id, str(index), metadata(), DirectoryInheritance.INDEPENDENT,
        )
        owned.add(directory.id)
        if index in (0, 39):
            counts.reset()
            entries = await browsing.list_children(writer, context.root_id)
            assert {entry.id for entry in entries} == owned
            assert counts.sessions == counts.reads["agent_credentials"] == 1
            assert counts.reads["filesystem_grants"] == 0
            budgets.append(counts.reads.copy())
    assert budgets[0] == budgets[1]


async def test_enabled_child_filter_and_anchor_inventory_batch_sibling_reads(
    creation_context: CreationContext, recipient: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    counts = QueryCounts()
    database = IncomingShareReadAudit(context.database, counts)
    browsing = create_filesystem_browsing(database=database, resolver=_RESOLVER)
    access = create_filesystem_access(database=database, resolver=_RESOLVER)
    budgets = []
    for index in range(40):
        file = await context.creation.create_file(_OWNER, context.root_id, str(index), metadata())
        await _share(context, recipient, file.id, recursive=False)
        if index in (0, 39):
            counts.reset()
            assert len(await browsing.list_children(recipient, context.root_id)) == index + 1
            assert len(await access.list_shared_with_me(recipient)) == index + 1
            assert counts.sessions == counts.reads["agent_credentials"] == 2
            budgets.append(counts.reads.copy())
    assert budgets[0] == budgets[1]
