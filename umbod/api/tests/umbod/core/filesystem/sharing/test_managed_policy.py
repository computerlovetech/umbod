from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.support.filesystem.sharing_policy import GROUP_SCOPE
from tests.umbod.core.filesystem.test_authorized_content import caller
from umbod.core.filesystem import AccessGrant, Permission, Principal, PrincipalType, RevisionConflict
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.filesystem.models import managed_principal
from umbod.core.filesystem.sharing import (
    FilesystemSharing, InvalidSharingPolicy, ManagedSharingTarget, ReplaceNodePolicy,
    ShareNodePolicy, SharingRecipientSearchQuery, SharingScope,
)
from umbod.core.group_grants.contracts import (
    DirectoryEntry, GrantSources, GrantTargetRegistry, TargetPolicy, TargetRegistration,
)
from umbod.core.group_grants.models import GrantTarget
from umbod.core.groups.models import GroupInstance, RegisterGroup
from umbod.core.persistence import ReadSession
from umbod.infrastructure import create_filesystem_sharing

from .conftest import SharingContext


SCOPE = SharingScope(recipient_types=frozenset({"managed"}))


class Directory:
    def __init__(self, kind: str, *identifiers: str) -> None:
        self.kind = kind
        self.targets = tuple(GrantTarget(kind=kind, target_id=value) for value in identifiers)
        self.groups: tuple[GroupInstance, ...] = ()

    def registration(self) -> TargetRegistration:
        return TargetRegistration(
            self.kind, TargetPolicy("replacement", frozenset({"filesystem"}), frozenset()),
            self.resolve, None, lambda session: self,
        )

    async def resolve(self, session: ReadSession, target: GrantTarget) -> GrantSources:
        return GrantSources(target, self.groups)

    async def lookup(self, target_ids: frozenset[str]) -> tuple[DirectoryEntry, ...]:
        return tuple(DirectoryEntry(target, "Same") for target in self.targets if target.target_id in target_ids)

    async def search(self, query: str, limit: int) -> tuple[DirectoryEntry, ...]:
        return tuple(DirectoryEntry(target, "Same") for target in self.targets[:limit])


def sharing(context: SharingContext, *directories: Directory) -> FilesystemSharing:
    return create_filesystem_sharing(
        database=context.database, resolver=VerifiedIdentityResolver(), issuer="issuer",
        registry=GrantTargetRegistry(tuple(directory.registration() for directory in directories)),
    )


def grant(target: GrantTarget, permission: Permission) -> ShareNodePolicy:
    return ShareNodePolicy(
        recipient=ManagedSharingTarget(type="managed", target=target), permissions=frozenset({permission}),
    )


def replacement(revision: str, *grants: ShareNodePolicy) -> ReplaceNodePolicy:
    return ReplaceNodePolicy(recipient_type="managed", expected_revision=revision, grants=grants)


@pytest.mark.asyncio
async def test_managed_search_is_bounded_but_policy_is_complete(context: SharingContext) -> None:
    directory = Directory("test", *(uuid4().hex for _ in range(55)))
    service = sharing(context, directory)
    node = context.node.id
    result = await service.search_recipients(caller(), node, SharingRecipientSearchQuery(query="Same", scope=SCOPE))
    assert len(result.recipients) == 50 and result.has_more
    before = await service.inspect(caller(), node, SCOPE)
    commands = tuple(grant(target, Permission.READ) for target in directory.targets)
    saved = await service.replace(caller(), node, replacement(before.revision, *commands))
    assert {row.recipient.target for row in saved.grants} == set(directory.targets)
    assert await service.inspect(caller(), node, SCOPE) == saved


@pytest.mark.asyncio
async def test_protected_matches_do_not_consume_search_slots_or_signal_more_results(context: SharingContext) -> None:
    directory = Directory("test", *(uuid4().hex for _ in range(52)))
    service = sharing(context, directory)
    node = context.node.id
    for target in directory.targets[:2]:
        await context.policies.add_grant(AccessGrant(
            node_id=node, principal=managed_principal(target, "issuer"), permissions={Permission.DELETE}, recursive=False, rights_version="v1",
        ))
    result = await service.search_recipients(caller(), node, SharingRecipientSearchQuery(query="Same", scope=SCOPE))
    assert {row.target for row in result.recipients} == set(directory.targets[2:])
    assert not result.has_more


@pytest.mark.asyncio
async def test_same_id_and_label_across_kinds_remain_distinct_for_search_union_and_replacement(context: SharingContext) -> None:
    identifier = uuid4().hex
    first, second = Directory("first", identifier), Directory("second", identifier)
    service = sharing(context, second, first)
    node = context.node.id
    result = await service.search_recipients(caller(), node, SharingRecipientSearchQuery(query="Same", scope=SCOPE))
    assert tuple(row.target for row in result.recipients) == (*first.targets, *second.targets)
    before = await service.inspect(caller(), node, GROUP_SCOPE)
    assert before.managed_kinds == ("first", "second")
    read, second_read = (grant(row.target, Permission.READ) for row in result.recipients)
    exact = ShareNodePolicy(recipient=second_read.recipient, permissions={Permission.WRITE}, recursive=False)
    initial = await service.replace(caller(), node, replacement(before.revision, read, exact))
    assert [row.recursive for row in initial.grants] == [True, False]
    added = await service.share(caller(), node, second_read)
    assert added.permissions == {Permission.WRITE, Permission.READ}
    assert not added.recursive
    summary = (await service.summarize_nodes(caller(), (node,))).nodes[0]
    assert [row.permissions for row in summary.grants] == [{Permission.READ}, added.permissions]
    revision = (await service.inspect(caller(), node, GROUP_SCOPE)).revision
    after = await service.replace(caller(), node, replacement(revision, second_read))
    assert len(after.grants) == 1
    assert after.grants[0].recipient == result.recipients[1]
    assert not after.grants[0].recursive


@pytest.mark.asyncio
async def test_unavailable_directory_key_and_changed_kinds_invalidate_cross_scope_writes(context: SharingContext) -> None:
    directory = Directory("test", uuid4().hex)
    service = sharing(context, directory)
    node = context.node.id
    command = grant(directory.targets[0], Permission.READ)
    await service.share(caller(), node, command)
    before = await service.inspect(caller(), node, GROUP_SCOPE)
    directory.targets = ()
    with pytest.raises(RevisionConflict):
        await service.replace(caller(), node, ReplaceNodePolicy(recipient_type="group", expected_revision=before.revision, grants=()))
    protected = await service.inspect(caller(), node, SCOPE)
    assert protected.blocked_recipients == (command.recipient,)
    with pytest.raises(RevisionConflict):
        await sharing(context).replace(caller(), node, replacement(protected.revision))
    assert await service.replace(caller(), node, replacement(protected.revision)) == protected
    assert len(await context.policies.list_grants(node)) == 1


@pytest.mark.asyncio
async def test_unsafe_local_grants_block_search_and_addition_without_exposing_foreign_rows(context: SharingContext) -> None:
    directory = Directory("test", uuid4().hex, uuid4().hex)
    service = sharing(context, directory)
    node = context.node.id
    await context.groups.register_group(RegisterGroup(group_id="team"))
    unsafe, valid = directory.targets
    protected = (
        managed_principal(unsafe, "issuer"), managed_principal(valid, "foreign"),
        Principal(type=PrincipalType.MANAGED, issuer="issuer", id="malformed"),
        Principal(type=PrincipalType.GROUP, issuer="issuer", id="team"),
        Principal(type=PrincipalType.USER, issuer="issuer", id="user"),
    )
    for principal in protected:
        await context.policies.add_grant(AccessGrant(
            node_id=node, principal=principal, permissions={Permission.SHARE}, recursive=False, rights_version="v1",
        ))
    result = await service.search_recipients(caller(), node, SharingRecipientSearchQuery(query="Same", scope=SCOPE))
    assert tuple(row.target for row in result.recipients) == (valid,)
    command = grant(unsafe, Permission.READ)
    with pytest.raises(InvalidSharingPolicy):
        await service.share(caller(), node, command)
    await service.share(caller(), node, grant(valid, Permission.READ))
    before = await service.inspect(caller(), node, SCOPE)
    assert before.blocked_recipients == (command.recipient,)
    with pytest.raises(InvalidSharingPolicy):
        await service.replace(caller(), node, replacement(before.revision, command))
    await service.replace(caller(), node, replacement(before.revision))
    assert {row.principal for row in await context.policies.list_grants(node)} == set(protected)


@pytest.mark.asyncio
async def test_stale_group_instance_rejects_complete_edit_before_any_changes(context: SharingContext) -> None:
    first, second = Directory("first", uuid4().hex), Directory("second", uuid4().hex)
    service = sharing(context, first, second)
    node = context.node.id
    await service.share(caller(), node, grant(first.targets[0], Permission.READ))
    before = await service.inspect(caller(), node, SCOPE)
    second.groups = (GroupInstance(group_id="stale", instance_id=uuid4().hex),)
    command = grant(second.targets[0], Permission.DISCOVER)
    with pytest.raises(InvalidSharingPolicy):
        await service.replace(caller(), node, replacement(before.revision, command))
    assert await service.inspect(caller(), node, SCOPE) == before
    second.groups = ()
    assert (await service.replace(caller(), node, replacement(before.revision, command))).revision != before.revision


@pytest.mark.asyncio
async def test_managed_grants_accept_all_rights_and_reject_client_version(context: SharingContext) -> None:
    directory = Directory("test", uuid4().hex)
    service = sharing(context, directory)
    node = context.node.id
    target = directory.targets[0]
    command = grant(target, Permission.SHARE)
    with pytest.raises(ValidationError, match="rights_version"):
        ShareNodePolicy.model_validate({**command.model_dump(), "rights_version": "v2"})
    initial = await service.share(caller(), node, command)
    assert initial.permissions == {Permission.SHARE}
    added = await service.share(caller(), node, grant(target, Permission.DELETE))
    assert added.permissions == {Permission.SHARE, Permission.DELETE}
    before = await service.inspect(caller(), node, SCOPE)
    complete = ShareNodePolicy(recipient=command.recipient, permissions=frozenset(Permission))
    saved = await service.replace(caller(), node, replacement(before.revision, complete))
    assert saved.grants[0].permissions == frozenset(Permission)
    assert await service.inspect(caller(), node, SCOPE) == saved


def test_duplicate_typed_recipient_is_not_a_replacement() -> None:
    target = GrantTarget(kind="test", target_id=uuid4().hex)
    with pytest.raises(ValidationError, match="Policy keys must be unique"):
        replacement("revision", grant(target, Permission.WRITE), grant(target, Permission.READ))
