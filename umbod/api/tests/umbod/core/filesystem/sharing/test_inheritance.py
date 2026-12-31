import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio

from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.filesystem import AccessGrant, NodeKind, Ownership, Permission, Principal, PrincipalType, RevisionConflict, StorageFailure
from umbod.core.filesystem.authorization import FILESYSTEM_DISCOVERY_CHANGED, PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.models import DirectoryInheritance
from umbod.core.filesystem.sharing import ReplaceNodePolicy, SetDirectoryInheritance, SharingService
from umbod.core.filesystem.sharing.ports import SharingSession
from umbod.core.filesystem.stores.sharing import DatabaseSharingTransactions
from umbod.core.groups import RegisterGroup
from umbod.core.messaging import DatabaseEventStream
from tests.support.filesystem.sharing_policy import GROUP_SCOPE, group_commands
from tests.umbod.core.filesystem.test_authorized_content import alice, caller, metadata
from tests.umbod.core.filesystem.test_verified_identity import snapshot
from .conftest import SharingContext
from .test_policy import group, replace
from .test_policy_scope import ALL_SCOPE

pytestmark = pytest.mark.asyncio


def independent(revision: str) -> SetDirectoryInheritance:
    return SetDirectoryInheritance(expected_revision=revision, inheritance=DirectoryInheritance.INDEPENDENT)


@pytest_asyncio.fixture
async def granted(context: SharingContext) -> SharingContext:
    await context.groups.register_group(RegisterGroup(group_id="team"))
    await replace(context, (group("team"),))
    return context


async def test_transition_preserves_local_and_protected_grants_and_only_changes_invalidate(granted: SharingContext) -> None:
    context = granted
    await context.policies.add_grant(AccessGrant(
        node_id=context.node.id, principal=Principal(type=PrincipalType.GROUP, issuer="foreign", id="team"),
        permissions=set(), recursive=False,
    ))
    stored = await context.policies.list_grants(context.node.id)
    service, node_id = context.service, context.node.id
    before = await service.inspect(caller(), node_id, ALL_SCOPE)
    events = DatabaseEventStream(context.database)
    checkpoint = (await events.list_after(0, 100))[-1].sequence
    changed = await service.set_inheritance(caller(), node_id, independent(before.revision))
    assert changed.revision != before.revision
    assert changed.grants == before.grants
    assert changed.inheritance == DirectoryInheritance.INDEPENDENT
    assert await service.set_inheritance(caller(), node_id, independent(changed.revision)) == changed
    assert await service.replace(caller(), node_id, ReplaceNodePolicy(
        recipient_type="group", expected_revision=changed.revision, grants=group_commands((group("team"),)),
    )) == changed
    event, = await events.list_after(checkpoint, 100)
    assert event.event.event_type == FILESYSTEM_DISCOVERY_CHANGED
    assert event.event.subject == "filesystem" and event.event.metadata == {}
    restored = await service.set_inheritance(caller(), node_id, SetDirectoryInheritance(
        inheritance=DirectoryInheritance.INHERIT, expected_revision=changed.revision,
    ))
    assert restored.inheritance == DirectoryInheritance.INHERIT
    assert restored.revision != changed.revision
    assert await context.policies.list_grants(node_id) == stored


@pytest.mark.parametrize("mode_first", [True, False])
async def test_grant_and_mode_compare_same_revision_even_for_stale_noop(granted: SharingContext, mode_first: bool) -> None:
    service, node_id = granted.service, granted.node.id
    before = await service.inspect(caller(), node_id, GROUP_SCOPE)
    grant = ReplaceNodePolicy(recipient_type="group", expected_revision=before.revision, grants=())
    mode = independent(before.revision)
    if mode_first:
        winner = await service.set_inheritance(caller(), node_id, mode)
        with pytest.raises(RevisionConflict):
            await service.replace(caller(), node_id, grant)
        with pytest.raises(RevisionConflict):
            await service.set_inheritance(caller(), node_id, mode)
    else:
        winner = await service.replace(caller(), node_id, grant)
        with pytest.raises(RevisionConflict):
            await service.set_inheritance(caller(), node_id, mode)
    assert await service.inspect(caller(), node_id, ALL_SCOPE) == winner


@pytest.mark.parametrize("inherited", [True, False])
async def test_admin_with_share_is_not_exact_owner(context: SharingContext, inherited: bool) -> None:
    child = await context.namespace.create_node(context.node.id, "child", NodeKind.DIRECTORY, metadata())
    await context.groups.register_group(RegisterGroup(group_id="admin"))
    await context.policies.set_owner(Ownership(node_id=child.id, owner=alice()))
    await context.policies.add_grant(AccessGrant(
        node_id=context.node.id if inherited else child.id,
        principal=Principal(type=PrincipalType.GROUP, issuer="issuer", id="admin"),
        permissions=set(Permission), recursive=True,
    ))
    actor = snapshot("bob", "issuer", ("admin",))
    before = await context.service.inspect(actor, child.id, ALL_SCOPE)
    assert before.inheritance == DirectoryInheritance.INHERIT
    assert not before.can_edit_inheritance
    for revision in (before.revision, "stale"):
        with pytest.raises(PermissionDenied):
            await context.service.set_inheritance(actor, child.id, independent(revision))
    assert await context.service.inspect(actor, child.id, ALL_SCOPE) == before


class PausedTransactions(DatabaseSharingTransactions):
    def __init__(self, context: SharingContext) -> None:
        super().__init__(context.database, registry=DEFAULT_TARGET_REGISTRY)
        self.written = asyncio.Event()
        self.release = asyncio.Event()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[SharingSession]:
        async with super().transaction() as session:
            yield session
            self.written.set()
            await self.release.wait()


async def test_grant_rechecks_revision_after_serialized_mode_write(granted: SharingContext) -> None:
    node_id = granted.node.id
    before = await granted.service.inspect(caller(), node_id, GROUP_SCOPE)
    transactions = PausedTransactions(granted)
    service = SharingService(VerifiedIdentityResolver(), transactions, "issuer")
    started = asyncio.Event()

    async def revoke() -> None:
        started.set()
        await granted.service.replace(caller(), node_id, ReplaceNodePolicy(
            recipient_type="group", expected_revision=before.revision, grants=(),
        ))

    mode = asyncio.create_task(service.set_inheritance(caller(), node_id, independent(before.revision)))
    await asyncio.wait_for(transactions.written.wait(), 5)
    pending = asyncio.create_task(revoke())
    await started.wait()
    assert not pending.done()
    transactions.release.set()
    changed = await mode
    with pytest.raises(RevisionConflict):
        await pending
    assert await granted.service.inspect(caller(), node_id, ALL_SCOPE) == changed


class AbortedTransactions(DatabaseSharingTransactions):
    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[SharingSession]:
        async with super().transaction() as session:
            yield session
            raise StorageFailure("Aborted")


async def test_rollback_restores_policy_and_unsent_discovery_events(granted: SharingContext) -> None:
    context = granted
    before = await context.service.inspect(caller(), context.node.id, ALL_SCOPE)
    events = DatabaseEventStream(context.database)
    previous = await events.list_after(0, 100)
    service = SharingService(VerifiedIdentityResolver(), AbortedTransactions(context.database, registry=DEFAULT_TARGET_REGISTRY), "issuer")
    with pytest.raises(StorageFailure, match="Aborted"):
        await service.set_inheritance(caller(), context.node.id, independent(before.revision))
    assert await context.service.inspect(caller(), context.node.id, ALL_SCOPE) == before
    assert await events.list_after(0, 100) == previous
