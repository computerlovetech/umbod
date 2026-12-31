import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import create_autospec
from uuid import uuid4

import pytest

from umbod.core.filesystem import (
    AccessControlDriver, AccessGrant, ContentRef, FilesystemSession, FilesystemTransactions,
    MissingNode, NamespaceDriver, NodeId, NodeKind, Ownership, OwnershipNotFound, Permission, Principal,
    PrincipalType, RevisionConflict, StorageFailure, WrongNodeKind,
)
from umbod.core.filesystem.authorization import PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.filesystem.models import managed_principal
from tests.umbod.core.filesystem.test_creation_acceptance import CreationContext, creation_context as creation_context
from tests.umbod.core.filesystem.test_managed_operations import item_writer as item_writer, writer as writer
from umbod.core.filesystem.deletion import DeletionService, FilesystemDeletion
from tests.umbod.core.filesystem.test_authorized_content import ContentContext, alice, caller, metadata, stream
from tests.umbod.core.filesystem.test_authorized_content import content_context as content_context
from tests.umbod.core.filesystem.test_verified_identity import snapshot
from tests.support.filesystem.namespaces import set_shared_access


def deletion(context: ContentContext) -> FilesystemDeletion:
    return DeletionService(VerifiedIdentityResolver(), context.transactions)


def bob() -> Principal:
    return Principal(type=PrincipalType.USER, issuer="issuer", id="bob")


@pytest.mark.asyncio
async def test_removal_clears_all_policies_but_retains_bytes_and_releases_name(content_context: ContentContext) -> None:
    context = content_context
    node = await context.service.upload(caller(), content_context.root_id, "file", metadata(), stream(b"bytes"))
    stored = await context.namespace.get_node(node.id)
    assert isinstance(stored.content, ContentRef)
    sibling = await context.creation.create_file(caller(), context.root_id, "sibling", metadata())
    sibling_node = await context.namespace.get_node(sibling.id)
    sibling_owner = await context.policies.get_owner(sibling.id)
    sibling_grant = AccessGrant(node_id=sibling.id, principal=bob(), permissions={Permission.READ}, recursive=False)
    await context.policies.add_grant(sibling_grant)
    await context.policies.add_grant(AccessGrant(node_id=node.id, principal=bob(), permissions=set(Permission), recursive=True))
    await deletion(context).delete_file(caller(), node.id, expected_revision=node.revision)
    with pytest.raises(MissingNode):
        await context.namespace.get_node(node.id)
    with pytest.raises(OwnershipNotFound):
        await context.policies.get_owner(node.id)
    assert await context.policies.list_grants(node.id) == []
    assert await context.namespace.list_children(context.root_id) == [sibling_node]
    assert await context.policies.get_owner(sibling.id) == sibling_owner
    assert await context.policies.list_grants(sibling.id) == [sibling_grant]
    assert b"".join([chunk async for chunk in context.content.get(stored.content.key)]) == b"bytes"
    recreated = await context.creation.create_file(caller(), content_context.root_id, "file", metadata())
    assert recreated.id != node.id
    with pytest.raises(PermissionDenied):
        await deletion(context).delete_file(caller(), node.id, expected_revision=node.revision)


@pytest.mark.asyncio
@pytest.mark.parametrize("permissions", [set(), {Permission.DISCOVER}, {Permission.DELETE}, {Permission.DISCOVER, Permission.WRITE}, {Permission.DISCOVER, Permission.READ}])
async def test_both_direct_discover_and_delete_are_required(content_context: ContentContext, permissions: set[Permission]) -> None:
    context = content_context
    node = await context.creation.create_file(caller(), content_context.root_id, "file", metadata())
    await context.policies.add_grant(AccessGrant(node_id=node.id, principal=bob(), permissions=permissions, recursive=False))
    for identifier in (node.id, uuid4()):
        with pytest.raises(PermissionDenied):
            await deletion(context).check_delete_eligibility(snapshot("bob", "issuer", ()), identifier)
        with pytest.raises(PermissionDenied):
            await deletion(context).delete_file(snapshot("bob", "issuer", ()), identifier, expected_revision=999)
    assert (await context.namespace.get_node(node.id)).revision == node.revision


@pytest.mark.asyncio
@pytest.mark.parametrize("group", [False, True])
async def test_direct_sharing_authority_survives_namespace_revocation_until_explicit_revoke(content_context: ContentContext, group: bool) -> None:
    context = content_context
    node = await context.creation.create_file(caller(), content_context.root_id, "file", metadata())
    principal = Principal(type=PrincipalType.GROUP, issuer="issuer", id="team") if group else bob()
    actor = snapshot("bob", "issuer", ("team",))
    grant = AccessGrant(node_id=node.id, principal=principal, permissions={Permission.DISCOVER, Permission.DELETE}, recursive=False)
    await context.policies.add_grant(grant)
    await deletion(context).check_delete_eligibility(actor, node.id)
    assert await context.namespace.get_node(node.id)
    await set_shared_access(context.database, context.root_id, writable=False, discoverable=False)
    await deletion(context).check_delete_eligibility(actor, node.id)
    await context.policies.remove_grant(node.id, principal)
    with pytest.raises(PermissionDenied):
        await deletion(context).delete_file(actor, node.id, expected_revision=node.revision)
    await set_shared_access(context.database, context.root_id, writable=True, discoverable=True)
    await deletion(context).delete_file(actor, node.id, expected_revision=node.revision)
    with pytest.raises(MissingNode):
        await context.namespace.get_node(node.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("recursive", [False, True])
async def test_recursive_and_foreign_grants_never_authorize_nonmembers(content_context: ContentContext, recursive: bool) -> None:
    context = content_context
    node = await context.creation.create_file(caller(), content_context.root_id, "file", metadata())
    await context.policies.add_grant(AccessGrant(node_id=content_context.root_id, principal=bob(), permissions=set(Permission), recursive=recursive))
    await context.policies.add_grant(AccessGrant(node_id=node.id, principal=Principal(type=PrincipalType.USER, issuer="other", id="bob"), permissions=set(Permission), recursive=True))
    with pytest.raises(PermissionDenied):
        await deletion(context).delete_file(snapshot("bob", "issuer", ()), node.id, expected_revision=node.revision)


@pytest.mark.asyncio
async def test_managed_ownerless_node_is_authorized_but_unresolved_identity_denies(content_context: ContentContext) -> None:
    context = content_context
    node = await context.namespace.create_node(content_context.root_id, "unowned", NodeKind.FILE, metadata())
    await context.policies.add_grant(AccessGrant(node_id=node.id, principal=alice(), permissions=set(Permission), recursive=False))
    await deletion(context).check_delete_eligibility(caller(), node.id)
    with pytest.raises(PermissionDenied):
        await deletion(context).delete_file(snapshot("alice", "issuer", ("",)), node.id, expected_revision=node.revision)


@pytest.mark.asyncio
async def test_stale_authorized_revision_preserves_node_and_policies(content_context: ContentContext) -> None:
    context = content_context
    node = await context.creation.create_file(caller(), content_context.root_id, "file", metadata())
    stored = await context.namespace.get_node(node.id)
    owner = await context.policies.get_owner(node.id)
    grant = AccessGrant(node_id=node.id, principal=bob(), permissions={Permission.DISCOVER}, recursive=False)
    await context.policies.add_grant(grant)
    with pytest.raises(RevisionConflict):
        await deletion(context).delete_file(caller(), node.id, expected_revision=node.revision + 1)
    assert await context.namespace.get_node(node.id) == stored
    assert await context.policies.get_owner(node.id) == owner
    assert await context.policies.list_grants(node.id) == [grant]


@pytest.mark.asyncio
@pytest.mark.parametrize("root", [False, True])
async def test_authorized_directories_and_root_cannot_be_removed(content_context: ContentContext, root: bool) -> None:
    context = content_context
    if root:
        await context.policies.set_owner(Ownership(node_id=content_context.root_id, owner=alice()))
        node = await context.namespace.get_node(context.root_id)
    else:
        node = await context.creation.create_directory(caller(), content_context.root_id, "folder", metadata())
    with pytest.raises(WrongNodeKind):
        await deletion(context).check_delete_eligibility(caller(), node.id)
    with pytest.raises(WrongNodeKind):
        await deletion(context).delete_file(caller(), node.id, expected_revision=999)
    assert await context.namespace.get_node(node.id)


@pytest.mark.asyncio
async def test_managed_deletion_rechecks_item_rights_in_the_removal_session(
    creation_context: CreationContext, item_writer: ManagedFilesystemCaller,
) -> None:
    context = creation_context
    service = DeletionService(VerifiedIdentityResolver(), context.transactions)
    node = await context.creation.create_file(caller(), context.root_id, "target", metadata())
    principal = managed_principal(item_writer.credential.target, item_writer.issuer)
    grant = AccessGrant(
        node_id=node.id, principal=principal, permissions={Permission.DISCOVER, Permission.DELETE}, recursive=False,
    )
    await context.policies.add_grant(grant)
    await service.check_delete_eligibility(item_writer, node.id)
    await context.policies.add_grant(grant.model_copy(update={"permissions": {Permission.DISCOVER, Permission.WRITE}}))
    with pytest.raises(PermissionDenied):
        await service.delete_file(item_writer, node.id, expected_revision=node.revision)
    with pytest.raises(PermissionDenied):
        await service.check_delete_eligibility(item_writer, node.id)
    await context.policies.add_grant(grant)
    await service.delete_file(item_writer, node.id, expected_revision=node.revision)
    with pytest.raises(MissingNode):
        await context.namespace.get_node(node.id)
    assert await context.policies.list_grants(node.id) == []


class GatedDeletionTransactions:
    def __init__(
        self, transactions: FilesystemTransactions, checked: asyncio.Event, release: asyncio.Event,
    ) -> None:
        self._transactions = transactions
        self._checked = checked
        self._release = release

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[FilesystemSession]:
        async with self._transactions.transaction() as session:
            namespace = create_autospec(NamespaceDriver, instance=True)
            namespace.get_node.side_effect = session.namespace.get_node

            async def delete_node(node_id: NodeId, *, expected_revision: int) -> None:
                self._checked.set()
                await self._release.wait()
                await session.namespace.delete_node(node_id, expected_revision=expected_revision)

            namespace.delete_node.side_effect = delete_node
            yield FilesystemSession(namespace=namespace, access_control=session.access_control)


@pytest.mark.asyncio
async def test_deletion_holds_serialized_transaction_from_authorization_through_cleanup(content_context: ContentContext) -> None:
    context = content_context
    node = await context.creation.create_file(caller(), content_context.root_id, "file", metadata())
    await context.policies.add_grant(AccessGrant(node_id=node.id, principal=bob(), permissions={Permission.DISCOVER, Permission.DELETE}, recursive=False))
    checked, release, revoking = asyncio.Event(), asyncio.Event(), asyncio.Event()
    service = DeletionService(VerifiedIdentityResolver(), GatedDeletionTransactions(context.transactions, checked, release))

    async def revoke() -> None:
        revoking.set()
        await set_shared_access(context.database, context.root_id, writable=False, discoverable=False)

    pending = asyncio.create_task(service.delete_file(snapshot("bob", "issuer", ("team",)), node.id, expected_revision=node.revision))
    await checked.wait()
    revocation = asyncio.create_task(revoke())
    await revoking.wait()
    assert not revocation.done()
    release.set()
    await pending
    await revocation
    with pytest.raises(MissingNode):
        await context.namespace.get_node(node.id)
    assert await context.policies.list_grants(node.id) == []


class FailingCleanupTransactions:
    def __init__(self, transactions: FilesystemTransactions) -> None:
        self._transactions = transactions

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[FilesystemSession]:
        async with self._transactions.transaction() as session:
            policies = create_autospec(AccessControlDriver, instance=True)
            policies.find_owner.side_effect = session.access_control.find_owner
            policies.list_namespace_policies.side_effect = session.access_control.list_namespace_policies
            policies.get_inheritance.side_effect = session.access_control.get_inheritance
            policies.list_grants.side_effect = session.access_control.list_grants

            async def clear_node(node_id: NodeId) -> None:
                await session.access_control.clear_node(node_id)
                raise RuntimeError("cleanup failed")

            policies.clear_node.side_effect = clear_node
            yield FilesystemSession(namespace=session.namespace, access_control=policies)


@pytest.mark.asyncio
async def test_policy_cleanup_failure_rolls_back_namespace_owner_and_grants(content_context: ContentContext) -> None:
    context = content_context
    node = await context.creation.create_file(caller(), content_context.root_id, "file", metadata())
    grant = AccessGrant(node_id=node.id, principal=bob(), permissions={Permission.READ}, recursive=False)
    await context.policies.add_grant(grant)
    owner = await context.policies.get_owner(node.id)
    service = DeletionService(VerifiedIdentityResolver(), FailingCleanupTransactions(context.transactions))
    with pytest.raises(StorageFailure):
        await service.delete_file(caller(), node.id, expected_revision=node.revision)
    assert (await context.namespace.get_node(node.id)).revision == node.revision
    assert await context.policies.get_owner(node.id) == owner
    assert await context.policies.list_grants(node.id) == [grant]


@pytest.mark.asyncio
async def test_namespace_and_policy_removal_ports_are_independent_and_revision_checked(content_context: ContentContext) -> None:
    context = content_context
    node = await context.creation.create_file(caller(), content_context.root_id, "file", metadata())
    sibling = await context.creation.create_file(caller(), content_context.root_id, "sibling", metadata())
    for principal in (bob(), Principal(type=PrincipalType.GROUP, issuer="issuer", id="team")):
        await context.policies.add_grant(AccessGrant(node_id=node.id, principal=principal, permissions={Permission.READ}, recursive=True))
    sibling_grant = AccessGrant(node_id=sibling.id, principal=bob(), permissions={Permission.READ}, recursive=False)
    await context.policies.add_grant(sibling_grant)
    with pytest.raises(RevisionConflict):
        await context.namespace.delete_node(node.id, expected_revision=node.revision + 1)
    await context.namespace.delete_node(node.id, expected_revision=node.revision)
    assert await context.policies.get_owner(node.id)
    await context.policies.clear_node(node.id)
    await context.policies.clear_node(node.id)
    assert await context.policies.list_grants(node.id) == []
    assert await context.namespace.get_node(sibling.id)
    assert (await context.policies.get_owner(sibling.id)).owner == alice()
    assert await context.policies.list_grants(sibling.id) == [sibling_grant]
    with pytest.raises(OwnershipNotFound):
        await context.policies.get_owner(node.id)
    with pytest.raises(WrongNodeKind):
        await context.namespace.delete_node(content_context.root_id, expected_revision=1)
    with pytest.raises(MissingNode):
        await context.namespace.delete_node(node.id, expected_revision=node.revision)
