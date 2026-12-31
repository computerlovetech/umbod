import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
import pytest_asyncio

from tests.umbod.core.filesystem.browsing.exploration.test_browse_read_budget import ReadOnlyAuditDatabase
from tests.umbod.core.filesystem.test_authorized_content import stream
from tests.umbod.core.filesystem.test_creation_acceptance import CreationContext, metadata
from tests.umbod.core.filesystem.test_creation_acceptance import creation_context as creation_context
from tests.umbod.core.filesystem.test_verified_identity import snapshot
from tests.umbod.rest.user_catalogue.query_budget_support import CountingDatabase, QueryCounts
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem import SYSTEM_ROOT_OWNER, Ownership, RevisionConflict
from umbod.core.filesystem.authorization import PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.authorization.managed import FilesystemCaller, ManagedFilesystemCaller
from umbod.core.filesystem.browsing import BrowsingExplorer, ListingLimits, NodeTarget, TreeLimits
from umbod.core.filesystem.content import ContentService
from umbod.core.filesystem.errors import InvalidMove, RootMutation, StorageFailure, WrongNodeKind
from umbod.core.filesystem.models import (
    AccessGrant, DirectoryInheritance, NodeUpdate, Permission, Principal, PrincipalType, RootParent, managed_principal,
)
from umbod.core.filesystem.namespace import ROOT_ID
from umbod.core.filesystem.namespaces import CreateSharedNamespace
from umbod.core.filesystem.namespaces.models import NamespaceLevel
from umbod.core.filesystem.stores.schema import NODE_ID, NODE_TABLE
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService, NamespaceAssignment
from umbod.core.filesystem.updates import NodeChanges, NodeUpdateService
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, ManagedCredential
from umbod.core.messaging import DatabaseEventStream
from umbod.core.persistence import (
    Database, DatabaseSession, DeleteQuery, Equals, PersistenceOperationError, ReadSession, TransactionMode,
)
from umbod.infrastructure import (
    InMemoryContentConfig, create_content_driver, create_filesystem_access, create_filesystem_browsing, create_filesystem_explorer,
    create_filesystem_namespace_management, create_filesystem_transactions,
)


pytestmark = pytest.mark.asyncio
_ACCESS = AdministratorAccess("admins")
_ADMIN = AdministratorPrincipal(memberships=("admins",))
_HUMAN = snapshot("alice", "issuer", ("team",))
_RESOLVER = VerifiedIdentityResolver()


async def _grant(context: CreationContext, caller: ManagedFilesystemCaller, access: NamespaceLevel) -> None:
    service = FilesystemGrantManagementService(context.database, _ACCESS, caller.issuer, registry=DEFAULT_TARGET_REGISTRY)
    target = caller.credential.target
    current = await service.read(_ADMIN, target)
    direct = () if access == "none" else tuple(
        NamespaceAssignment(namespace_id=row.namespace_id, access=access) for row in current.namespaces
    )
    await service.replace(
        _ADMIN, target, expected_etag=current.etag, enabled=True, node_shares_enabled=False, direct=direct,
    )


@pytest_asyncio.fixture
async def writer(creation_context: CreationContext) -> ManagedFilesystemCaller:
    credentials = create_agent_credential_service(creation_context.database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    issued = await credentials.create(
        _ADMIN, CreateAgent(display_name="Bot", memberships=(), expires_at=NeverExpires.NEVER),
    )
    verified = await credentials.verify_for_public_mcp(issued.token)
    target = DEFAULT_TARGET_REGISTRY.target("agent", verified.agent_id)
    credential = ManagedCredential(target, verified.credential_id, verified.audience)
    caller = ManagedFilesystemCaller(credential, DEFAULT_TARGET_REGISTRY, "issuer")
    await _grant(creation_context, caller, "read_write")
    return caller


@pytest_asyncio.fixture
async def item_writer(creation_context: CreationContext, writer: ManagedFilesystemCaller) -> ManagedFilesystemCaller:
    service = FilesystemGrantManagementService(
        creation_context.database, _ACCESS, writer.issuer, registry=writer.registry,
    )
    target = writer.credential.target
    current = await service.read(_ADMIN, target)
    await service.replace(
        _ADMIN, target, expected_etag=current.etag, enabled=True, node_shares_enabled=True, direct=(),
    )
    return writer


async def test_exact_parent_rights_allow_owned_creation_without_copying_grants(
    creation_context: CreationContext, item_writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    folder = await context.creation.create_directory(_HUMAN, context.root_id, "folder", metadata())
    grant = AccessGrant(
        node_id=folder.id, principal=managed_principal(item_writer.credential.target, item_writer.issuer),
        permissions={Permission.DISCOVER, Permission.WRITE}, recursive=False,
    )
    with pytest.raises(PermissionDenied):
        await context.creation.create_file(item_writer, folder.id, "file", metadata())
    assert await context.namespace.list_children(folder.id) == []
    await context.policies.add_grant(grant)
    direct = await context.creation.create_file(item_writer, folder.id, "file", metadata())
    nested = await context.creation.create_directory(item_writer, folder.id, "nested", metadata())
    file = await context.creation.create_file(item_writer, nested.id, "file", metadata())
    for node in (direct, nested, file):
        assert (await context.policies.get_owner(node.id)).owner == grant.principal
        assert not await context.policies.list_grants(node.id)


async def test_exact_file_writer_can_edit_metadata_but_not_rename_without_parent(
    creation_context: CreationContext, item_writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    file = await context.creation.create_file(_HUMAN, context.root_id, "file", metadata())
    await context.policies.add_grant(AccessGrant(
        node_id=file.id, principal=managed_principal(item_writer.credential.target, item_writer.issuer),
        permissions={Permission.DISCOVER, Permission.WRITE}, recursive=False,
    ))
    service = NodeUpdateService(_RESOLVER, context.transactions)
    edit = NodeChanges(metadata={"attributes": {"description": "changed"}}).to_core_patch()
    updated = await service.update_node(item_writer, file.id, edit, expected_revision=file.revision)
    assert updated.metadata.attributes["description"] == "changed"
    assert isinstance(updated.parent_id, RootParent)
    with pytest.raises(PermissionDenied):
        await service.update_node(
            item_writer, file.id, NodeChanges(name="new").to_core_patch(), expected_revision=updated.revision,
        )
    assert (await context.namespace.get_node(file.id)).name == "file"


@pytest.fixture(params=["human", "managed"])
def placement_writer(
    request: pytest.FixtureRequest, item_writer: ManagedFilesystemCaller,
) -> tuple[FilesystemCaller, Principal]:
    if request.param == "human":
        return snapshot("bob", "issuer", ()), Principal(type=PrincipalType.USER, issuer="issuer", id="bob")
    return item_writer, managed_principal(item_writer.credential.target, item_writer.issuer)


@pytest.mark.parametrize("visible", [False, True])
async def test_move_needs_write_on_every_descendant(
    creation_context: CreationContext, placement_writer: tuple[FilesystemCaller, Principal], visible: bool,
) -> None:
    context = creation_context
    actor, principal = placement_writer
    parent = await context.creation.create_directory(_HUMAN, context.root_id, "parent", metadata())
    folder = await context.creation.create_directory(_HUMAN, parent.id, "folder", metadata())
    leaf = await context.creation.create_file(_HUMAN, folder.id, "leaf", metadata())
    grant = AccessGrant(
        node_id=parent.id, principal=principal,
        permissions={Permission.DISCOVER, Permission.WRITE}, recursive=False,
    )
    await context.policies.add_grant(grant)
    target = await context.creation.create_directory(_HUMAN, parent.id, "target", metadata())
    for node in (folder, target):
        await context.policies.add_grant(grant.model_copy(update={"node_id": node.id}))
    if visible:
        await context.policies.add_grant(grant.model_copy(update={
            "node_id": leaf.id, "permissions": {Permission.DISCOVER},
        }))
    service = NodeUpdateService(_RESOLVER, context.transactions)
    patch = NodeChanges(name="renamed", parent_id=target.id).to_core_patch()
    with pytest.raises(InvalidMove):
        await service.update_node(actor, folder.id, patch, expected_revision=folder.revision)
    await context.policies.add_grant(grant.model_copy(update={"node_id": leaf.id}))
    result = await service.update_node(actor, folder.id, patch, expected_revision=folder.revision)
    assert result.name == "renamed" and result.parent_id == target.id


async def test_folder_move_reads_sibling_directories_in_batches(
    creation_context: CreationContext, placement_writer: tuple[FilesystemCaller, Principal],
) -> None:
    context = creation_context
    actor, principal = placement_writer
    parent = await context.creation.create_directory(_HUMAN, context.root_id, "parent", metadata())
    await context.policies.add_grant(AccessGrant(
        node_id=parent.id, principal=principal,
        permissions={Permission.DISCOVER, Permission.WRITE}, recursive=True,
    ))
    source = await context.creation.create_directory(_HUMAN, parent.id, "source", metadata())
    folder = await context.creation.create_directory(_HUMAN, source.id, "folder", metadata())
    await context.creation.create_directory(_HUMAN, folder.id, "first", metadata())
    target = await context.creation.create_directory(_HUMAN, parent.id, "target", metadata())
    counts = QueryCounts()
    transactions = create_filesystem_transactions(database=CountingDatabase(context.database, counts))
    service = NodeUpdateService(_RESOLVER, transactions)
    first = await service.update_node(
        actor, folder.id, NodeChanges(name="one", parent_id=target.id).to_core_patch(), expected_revision=folder.revision,
    )
    budget = counts.reads.copy()
    for index in range(39):
        await context.creation.create_directory(_HUMAN, folder.id, str(index), metadata())
    counts.reset()
    second = await service.update_node(
        actor, folder.id, NodeChanges(name="many", parent_id=source.id).to_core_patch(), expected_revision=first.revision,
    )
    assert second.name == "many"
    assert counts.reads == budget
    assert counts.sessions == 1
    assert counts.reads["agent_credentials"] == int(isinstance(actor, ManagedFilesystemCaller))


async def test_explicitly_shared_independent_root_can_be_renamed_but_not_moved(
    creation_context: CreationContext, item_writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    parent = await context.creation.create_directory(_HUMAN, context.root_id, "parent", metadata())
    folder = await context.creation.create_directory_with_inheritance(
        _HUMAN, parent.id, "folder", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    for node in (parent, folder):
        await context.policies.add_grant(AccessGrant(
            node_id=node.id, principal=managed_principal(item_writer.credential.target, item_writer.issuer),
            permissions={Permission.DISCOVER, Permission.WRITE}, recursive=True,
        ))
    service = NodeUpdateService(_RESOLVER, context.transactions)
    renamed = await service.update_node(
        item_writer, folder.id, NodeChanges(name="new").to_core_patch(), expected_revision=folder.revision,
    )
    assert renamed.name == "new"
    destination = await context.creation.create_directory(item_writer, parent.id, "destination", metadata())
    with pytest.raises(InvalidMove):
        await service.update_node(
            item_writer, folder.id, NodeChanges(parent_id=destination.id).to_core_patch(), expected_revision=renamed.revision,
        )
    assert (await context.namespace.get_node(folder.id)).parent_id == parent.id


@pytest.mark.parametrize("human", [True, False])
@pytest.mark.parametrize("difference", ["principal", "permission", "recursion"])
async def test_namespace_only_move_preserves_other_principals_incoming_recursive_rights(
    creation_context: CreationContext, writer: ManagedFilesystemCaller, difference: str, human: bool,
) -> None:
    context = creation_context
    actor = _HUMAN if human else writer
    source = await context.creation.create_directory(actor, context.root_id, "source", metadata())
    target = await context.creation.create_directory(actor, context.root_id, "target", metadata())
    file = await context.creation.create_file(actor, source.id, "file", metadata())
    principal = Principal(type=PrincipalType.USER, issuer="issuer", id="bob")
    grant = AccessGrant(node_id=source.id, principal=principal, permissions={Permission.SHARE}, recursive=True)
    await context.policies.add_grant(grant)
    equivalent = grant.model_copy(update={"node_id": target.id})
    unequal = equivalent.model_copy(update={
        "principal": {"principal": principal.model_copy(update={"issuer": "other"})},
        "permission": {"permissions": {Permission.DELETE}},
        "recursion": {"recursive": False},
    }[difference])
    await context.policies.add_grant(unequal)
    service = NodeUpdateService(_RESOLVER, context.transactions)
    patch = NodeChanges(parent_id=target.id).to_core_patch()
    with pytest.raises(InvalidMove):
        await service.update_node(actor, file.id, patch, expected_revision=file.revision)
    assert (await context.namespace.get_node(file.id)).parent_id == source.id
    await context.policies.remove_grant(target.id, unequal.principal)
    await context.policies.add_grant(equivalent)
    moved = await service.update_node(actor, file.id, patch, expected_revision=file.revision)
    assert moved.parent_id == target.id


async def test_boundaries_are_filtered_before_limits_and_tree_resolves_once(
    creation_context: CreationContext, writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    hidden = await context.creation.create_directory_with_inheritance(
        _HUMAN, context.root_id, "a", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    private = await context.creation.create_file(_HUMAN, hidden.id, "secret", metadata())
    visible = await context.creation.create_directory(_HUMAN, context.root_id, "b", metadata())
    leaf = await context.creation.create_file(_HUMAN, visible.id, "leaf", metadata())
    await _grant(context, writer, "read")
    counts = QueryCounts()
    database = ReadOnlyAuditDatabase(context.database, counts)
    browsing = create_filesystem_browsing(database=database, resolver=_RESOLVER)
    explorer = BrowsingExplorer(browsing)
    target = NodeTarget(type="node", node_id=context.root_id)
    tree = await explorer.read_tree(writer, target, TreeLimits(depth=3, max_entries=2))
    assert counts.sessions == counts.reads["agent_credentials"] == 1
    assert counts.reads["filesystem_namespaces"] == 1
    assert not counts.writes
    assert [entry.node.id for entry in tree.entries] == [visible.id, leaf.id]
    assert isinstance(tree.node.parent_id, RootParent)
    assert [item.id for item in tree.breadcrumbs.items] == [context.root_id]
    listing = await explorer.list_directory(writer, target, ListingLimits(max_entries=1))
    assert counts.sessions == counts.reads["agent_credentials"] == counts.reads["filesystem_namespaces"] == 2
    assert listing.entries == [visible] and not listing.truncated
    assert await browsing.list_children(writer, context.root_id) == [visible]
    assert counts.sessions == counts.reads["agent_credentials"] == counts.reads["filesystem_namespaces"] == 3
    assert not counts.writes
    for node in (hidden, private):
        with pytest.raises(PermissionDenied):
            await browsing.get_node(writer, node.id)
    with pytest.raises(PermissionDenied):
        await create_filesystem_explorer(database=database, resolver=_RESOLVER).browse_node(writer, visible.id)


async def test_managed_browsing_distinguishes_file_parent_from_storage_failure(
    creation_context: CreationContext, writer: ManagedFilesystemCaller, monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = creation_context
    file = await context.creation.create_file(writer, context.root_id, "file", metadata())
    browsing = create_filesystem_browsing(database=context.database, resolver=_RESOLVER)
    with pytest.raises(WrongNodeKind):
        await browsing.list_children(writer, file.id)
    with pytest.raises(WrongNodeKind):
        await BrowsingExplorer(browsing).read_tree(
            writer, NodeTarget(type="node", node_id=file.id), TreeLimits(depth=1, max_entries=1),
        )
    read = context.database.read_session

    @asynccontextmanager
    async def failed_read() -> AsyncIterator[ReadSession]:
        async with read() as session:
            yield session
            raise PersistenceOperationError("read failed")

    monkeypatch.setattr(context.database, "read_session", failed_read)
    with pytest.raises(StorageFailure) as failure:
        await browsing.list_children(writer, context.root_id)
    assert isinstance(failure.value.__cause__, PersistenceOperationError)


class _ColdBrowseDatabase(CountingDatabase):
    def __init__(self, database: Database, parties: int) -> None:
        super().__init__(database, QueryCounts())
        self.probes_closed = 0
        self.barrier = asyncio.Barrier(parties)
        self.probes = CountingDatabase(database, QueryCounts())
        self.modes: list[TransactionMode] = []

    @asynccontextmanager
    async def read_session(self) -> AsyncIterator[ReadSession]:
        async with self.probes.read_session() as session:
            yield session
        self.probes_closed += 1
        await self.barrier.wait()

    @asynccontextmanager
    async def session(self, *, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        assert self.probes_closed == self.barrier.parties
        self.modes.append(mode)
        async with super().session(mode=mode) as session:
            yield session


@pytest.mark.parametrize("authorized", [True, False])
async def test_concurrent_cold_browsing_serializes_initialization_and_rolls_back_denial(
    creation_context: CreationContext, writer: ManagedFilesystemCaller, authorized: bool,
) -> None:
    context = creation_context
    if not authorized:
        await _grant(context, writer, "none")
    async with context.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await session.delete(NODE_TABLE, DeleteQuery(Equals(NODE_ID, str(ROOT_ID)))) == 1
    events = DatabaseEventStream(context.database)
    before = await events.list_after(0, 100)
    database = _ColdBrowseDatabase(context.database, 2)
    browsing = create_filesystem_browsing(database=database, resolver=_RESOLVER)
    async with asyncio.timeout(5):
        results = await asyncio.gather(
            browsing.list_children(writer, context.root_id),
            browsing.list_children(writer, context.root_id),
            return_exceptions=True,
        )
    assert database.modes == [TransactionMode.SERIALIZED_WRITE] * 2
    assert database.probes.counts.reads == {"filesystem_nodes": 2}
    assert database.counts.sessions == 2
    assert database.counts.reads["agent_credentials"] == database.counts.reads["filesystem_namespaces"] == 2
    after = await events.list_after(0, 100)
    if authorized:
        assert results == [[], []]
        assert database.counts.writes["filesystem_nodes"] == 1
        assert len(after) == len(before) + 1
    else:
        assert all(isinstance(result, PermissionDenied) for result in results)
        assert database.counts.writes["filesystem_nodes"] == 2
        assert after == before
    async with context.transactions.read() as session:
        assert await session.namespace.root_exists() is authorized


async def test_managed_ownership_survives_namespace_revocation_without_item_access(
    creation_context: CreationContext, writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    folder = await context.creation.create_directory_with_inheritance(
        writer, context.root_id, "folder", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    file = await context.creation.create_file(writer, folder.id, "file", metadata())
    owner = managed_principal(writer.credential.target, writer.issuer)
    for node in (folder, file):
        assert (await context.policies.get_owner(node.id)).owner == owner
        assert not await context.policies.list_grants(node.id)
    browsing = create_filesystem_browsing(database=context.database, resolver=_RESOLVER)
    with pytest.raises(PermissionDenied):
        await browsing.get_node(_HUMAN, file.id)
    await _grant(context, writer, "none")
    with pytest.raises(PermissionDenied):
        await context.creation.create_file(writer, context.root_id, "denied", metadata())
    assert await browsing.get_node(writer, file.id) == file
    late = await context.creation.create_file(writer, folder.id, "late", metadata())
    assert await browsing.list_children(writer, folder.id) == [file, late]


async def test_replacing_legacy_system_content_preserves_custody_and_revision_checks(
    creation_context: CreationContext, writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    file = await context.creation.create_file(_HUMAN, context.root_id, "legacy", metadata())
    ownership = Ownership(node_id=file.id, owner=SYSTEM_ROOT_OWNER)
    await context.policies.set_owner(ownership)
    content = create_content_driver(InMemoryContentConfig(type="inmemory"))
    service = ContentService(_RESOLVER, context.transactions, content, 16)
    updated = await service.replace_content(writer, file.id, stream(b"updated"), expected_revision=file.revision)
    assert updated.revision == file.revision + 1
    assert not updated.permissions.can_share
    with pytest.raises(RevisionConflict):
        await service.replace_content(writer, file.id, stream(b"stale"), expected_revision=file.revision)
    assert await context.policies.get_owner(file.id) == ownership
    await _grant(context, writer, "none")
    with pytest.raises(PermissionDenied):
        await service.replace_content(writer, file.id, stream(b"denied"), expected_revision=updated.revision)


async def test_updates_and_bulk_enrichment_use_current_metadata_and_grants(
    creation_context: CreationContext, writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    folder = await context.creation.create_directory(_HUMAN, context.root_id, "folder", metadata())
    file = await context.creation.create_file(_HUMAN, context.root_id, "file", metadata())
    service = NodeUpdateService(_RESOLVER, context.transactions)
    patch = NodeChanges(
        name="renamed", parent_id=folder.id, metadata={"attributes": {"description": "current"}},
    ).to_core_patch()
    updated = await service.update_node(writer, file.id, patch, expected_revision=file.revision)
    assert updated.permissions.can_write and updated.visible_to.type == "namespace"
    assert not updated.permissions.can_share and updated.permissions.can_delete
    with pytest.raises(RevisionConflict):
        await service.update_node(writer, file.id, patch, expected_revision=file.revision)
    await _grant(context, writer, "read")
    counts = QueryCounts()
    access = create_filesystem_access(database=CountingDatabase(context.database, counts), resolver=_RESOLVER)
    projected, parent = await access.enrich_nodes(writer, [file, folder])
    assert counts.sessions == counts.reads["agent_credentials"] == 1
    assert projected.name == "renamed" and projected.parent_id == parent.id
    assert projected.metadata.attributes["description"] == "current"
    assert projected.revision == updated.revision
    assert projected.permissions.can_read and not projected.permissions.can_write
    with pytest.raises(PermissionDenied):
        await service.update_node(writer, file.id, patch, expected_revision=updated.revision)
    await context.policies.set_inheritance(folder.id, DirectoryInheritance.INDEPENDENT)
    with pytest.raises(PermissionDenied):
        await access.enrich_nodes(writer, [file])


async def test_managed_enrichment_reads_one_or_forty_siblings_in_the_same_read_budget(
    creation_context: CreationContext, writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    files = [
        await context.creation.create_file(_HUMAN, context.root_id, str(index), metadata())
        for index in range(40)
    ]
    counts = QueryCounts()
    access = create_filesystem_access(database=ReadOnlyAuditDatabase(context.database, counts), resolver=_RESOLVER)
    await access.enrich_nodes(writer, files[:1])
    budget = counts.reads.copy()
    counts.reset()
    projected = await access.enrich_nodes(writer, files[::-1])
    assert [node.id for node in projected] == [node.id for node in files[::-1]]
    assert counts.sessions == counts.reads["agent_credentials"] == 1
    assert counts.reads["filesystem_namespaces"] == counts.reads["filesystem_directory_boundaries"] == 1
    assert counts.reads == budget


async def test_bulk_enrichment_denies_entire_batch_after_move_behind_boundary_or_disappearance(
    creation_context: CreationContext, writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    hidden = await context.creation.create_directory_with_inheritance(
        _HUMAN, context.root_id, "hidden", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    visible = await context.creation.create_file(_HUMAN, context.root_id, "visible", metadata())
    moved = await context.creation.create_file(_HUMAN, context.root_id, "moved", metadata())
    access = create_filesystem_access(database=context.database, resolver=_RESOLVER)
    assert len(await access.enrich_nodes(writer, [visible, moved])) == 2
    await context.namespace.update_details(
        moved.id, details=NodeUpdate(name=moved.name, parent_id=hidden.id, metadata=moved.metadata),
        expected_revision=moved.revision,
    )
    with pytest.raises(PermissionDenied):
        await access.enrich_nodes(writer, [visible, moved])
    with pytest.raises(PermissionDenied):
        await access.enrich_nodes(writer, [visible, moved.model_copy(update={"id": uuid4()})])


async def test_managed_root_allows_metadata_but_not_rename_or_cross_namespace_move(
    creation_context: CreationContext, writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    management = create_filesystem_namespace_management(database=context.database, issuer="issuer")
    other = await management.create(CreateSharedNamespace(name="Other"))
    await _grant(context, writer, "read_write")
    service = NodeUpdateService(_RESOLVER, context.transactions)
    change = NodeChanges(metadata={"attributes": {"description": "attempt"}}).to_core_patch()
    await service.check_update_eligibility(writer, context.root_id)
    root = await service.update_node(writer, context.root_id, change, expected_revision=1)
    assert root.metadata.attributes["description"] == "attempt"
    with pytest.raises(RootMutation):
        await service.update_node(
            writer, context.root_id, NodeChanges(name="new").to_core_patch(), expected_revision=root.revision,
        )
    file = await context.creation.create_file(writer, context.root_id, "file", metadata())
    move = NodeChanges(parent_id=other.root_node_id).to_core_patch()
    with pytest.raises(InvalidMove):
        await service.update_node(writer, file.id, move, expected_revision=file.revision)
    assert (await context.namespace.get_node(file.id)).parent_id == context.root_id


@pytest.mark.parametrize("rename", [True, False])
async def test_managed_placement_rejects_independent_descendants(
    creation_context: CreationContext, writer: ManagedFilesystemCaller, rename: bool,
) -> None:
    context = creation_context
    folder = await context.creation.create_directory(writer, context.root_id, "folder", metadata())
    other = await context.creation.create_directory(writer, context.root_id, "other", metadata())
    await context.creation.create_directory_with_inheritance(
        _HUMAN, folder.id, "hidden", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    changes = NodeChanges(name="new", parent_id=other.id) if rename else NodeChanges(parent_id=other.id)
    with pytest.raises(InvalidMove):
        await NodeUpdateService(_RESOLVER, context.transactions).update_node(
            writer, folder.id, changes.to_core_patch(), expected_revision=folder.revision,
        )
    assert (await context.namespace.get_node(folder.id)).revision == folder.revision
