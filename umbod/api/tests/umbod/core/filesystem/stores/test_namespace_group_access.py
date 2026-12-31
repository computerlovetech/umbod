import asyncio
from typing import Literal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.support.groups import delete_group
from umbod.core.groups import GroupDeleted
from umbod.core.filesystem import (
    AccessGrant, NodeKind, NodeMetadata, Ownership, Permission, Principal, PrincipalType,
)
from umbod.core.filesystem.authorization import FILESYSTEM_DISCOVERY_CHANGED, VerifiedIdentityResolver
from umbod.core.filesystem.authorization.discovery import EffectivePermissionEvaluator
from umbod.core.filesystem.errors import PolicyRevisionConflict
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace,
    NamespaceAccessChange,
    NamespaceGroupAccess,
    SaveSharedNamespaceDescription,
    UnknownNamespaceGroup,
    NamespaceGroupAccessChange,
    NamespaceGroupAccessFailure,
    NamespacePolicy,
    SaveSharedNamespace,
    SharedNamespaceView,
)
from umbod.core.filesystem.stores.discovery import DatabaseFilesystemAuthorizationReader
from umbod.core.filesystem.stores.namespaces import persist_policy
from umbod.core.groups.models import GroupInUse, GroupInstance, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.persistence import Database, PersistenceRuntime, TransactionMode
from umbod.infrastructure import (
    create_access_control_driver,
    create_filesystem_namespace_management,
    create_filesystem_namespaces,
    create_namespace_driver,
    create_namespace_group_access_patcher,
)
from tests.umbod.core.filesystem.test_database_persistence import FailingCommitDatabase
from tests.umbod.core.filesystem.test_verified_identity import snapshot


_ISSUER = "issuer"
_TARGET_ID = "Téam "
_SIBLING_ID = "Téam"
_READ = frozenset({Permission.DISCOVER, Permission.READ})
_READ_WRITE = _READ | {Permission.WRITE, Permission.DELETE}


type Access = Literal["read", "read_write", "none"]


def _groups(access: Access) -> list[NamespaceGroupAccess]:
    groups = [NamespaceGroupAccess(group_id=_SIBLING_ID, access="read_write")]
    if access != "none":
        groups.insert(0, NamespaceGroupAccess(group_id=_TARGET_ID, access=access))
    return groups


async def _instance(database: Database, group_id: str) -> GroupInstance:
    instance = await DatabaseGroupInstanceLookup(database).find_group_instance(group_id)
    assert instance is not None
    return instance


async def _shared(database: Database, access: Access) -> tuple[SharedNamespaceView, GroupInstance]:
    groups = create_group_management(database)
    for group_id in (_TARGET_ID, _SIBLING_ID):
        await groups.register_group(RegisterGroup(group_id=group_id))
    view = await create_filesystem_namespace_management(database=database, issuer=_ISSUER).create(
        CreateSharedNamespace(name="Shared", description="Workspace notes", access_changes=[
            NamespaceAccessChange(**(await _instance(database, entry.group_id)).model_dump(), access=entry.access)
            for entry in _groups(access)
        ]),
    )
    assert isinstance(view, SharedNamespaceView)
    return view, await _instance(database, _TARGET_ID)


def _change(view: SharedNamespaceView, access: Access) -> NamespaceGroupAccessChange:
    return NamespaceGroupAccessChange(namespace_id=view.id, expected_revision=view.revision, access=access)


async def _policy(database: Database) -> NamespacePolicy:
    return (await DatabaseFilesystemAuthorizationReader(database).read()).namespaces[0]


@pytest.mark.parametrize("revision", [0, -1, "1", True, 1.0])
def test_command_requires_a_strict_positive_revision(revision: object) -> None:
    with pytest.raises(ValidationError):
        NamespaceGroupAccessChange.model_validate({"namespace_id": uuid4(), "expected_revision": revision, "access": "read"})


@pytest.mark.asyncio
@pytest.mark.parametrize(("before", "after", "permissions"), [
    ("none", "read", _READ),
    ("read", "read_write", _READ_WRITE),
    ("read_write", "read", _READ),
    ("read", "none", frozenset()),
])
async def test_patch_replaces_only_the_exact_groups_recursive_bundle(
    filesystem_runtime: PersistenceRuntime, before: Access, after: Access, permissions: frozenset[Permission],
) -> None:
    database = filesystem_runtime.database
    view, target = await _shared(database, before)
    namespace = create_namespace_driver(database=database)
    root = await namespace.get_node(view.root_node_id)
    child = await namespace.create_node(root.id, "Child", NodeKind.DIRECTORY, NodeMetadata(content_type="text/plain", attributes={}))
    acl = create_access_control_driver(database=database)
    owner = Ownership(node_id=child.id, owner=Principal(type=PrincipalType.USER, issuer=_ISSUER, id="alice"))
    direct = AccessGrant(node_id=child.id, principal=Principal(type=PrincipalType.USER, issuer=_ISSUER, id="bob"), permissions=_READ, recursive=False)
    await acl.set_owner(owner)
    await acl.add_grant(direct)
    root_owner = await acl.get_owner(root.id)
    prior_policy = await _policy(database)
    sibling_grant = next(grant for grant in prior_policy.grants if grant.principal.id == _SIBLING_ID)
    events = DatabaseEventStream(database)
    marker = (await events.list_after(0, 100))[-1].sequence

    patcher = create_namespace_group_access_patcher(database=database, issuer=_ISSUER)
    assert await patcher.patch_group_access(target, _change(view, after)) == "applied"

    discovery = await DatabaseFilesystemAuthorizationReader(database).read()
    (policy,) = discovery.namespaces
    principal = Principal(type=PrincipalType.GROUP, issuer=_ISSUER, id=_TARGET_ID)
    target_grants = tuple(grant for grant in policy.grants if grant.principal == principal)
    assert tuple(grant for grant in policy.grants if grant.principal != principal) == (sibling_grant,)
    assert len(target_grants) == bool(permissions)
    for grant in target_grants:
        assert (grant.node_id, grant.permissions, grant.recursive) == (root.id, permissions, True)
    evaluator = EffectivePermissionEvaluator(frozenset({principal}), discovery.nodes, discovery.ownerships, discovery.grants, discovery.namespaces)
    assert evaluator.permissions(child.id) == permissions
    management = create_filesystem_namespace_management(database=database, issuer=_ISSUER)
    groups = _groups(after)
    if before == "none":
        groups.reverse()
    assert await management.list() == [view.model_copy(update={"groups": groups, "revision": view.revision + 1})]
    assert await namespace.get_node(root.id) == root
    assert await namespace.get_node(child.id) == child
    assert await acl.get_owner(root.id) == root_owner
    assert await acl.get_owner(child.id) == owner
    assert await acl.list_grants(child.id) == [direct]
    assert await _instance(database, _TARGET_ID) == target
    assert [entry.event.event_type for entry in await events.list_after(marker, 100)] == [FILESYSTEM_DISCOVERY_CHANGED]


@pytest.mark.asyncio
@pytest.mark.parametrize("access", ["read", "none"])
async def test_matching_bundle_is_noop_only_with_current_revision(
    filesystem_runtime: PersistenceRuntime, access: Access,
) -> None:
    database = filesystem_runtime.database
    view, group = await _shared(database, access)
    patcher = create_namespace_group_access_patcher(database=database, issuer=_ISSUER)
    events = DatabaseEventStream(database)
    prior_events = await events.list_after(0, 100)
    command = _change(view, access)
    stale = command.model_copy(update={"expected_revision": command.expected_revision + 1})

    assert await patcher.patch_group_access(group, command) == "applied"
    assert await patcher.patch_group_access(group, stale) == NamespaceGroupAccessFailure.FILESYSTEM_POLICY_STALE
    assert await create_filesystem_namespace_management(database=database, issuer=_ISSUER).list() == [view]
    assert await events.list_after(0, 100) == prior_events


@pytest.mark.asyncio
async def test_deleted_recreated_and_foreign_group_instances_fail_before_namespace_lookup(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    view, original = await _shared(database, "none")
    groups = create_group_management(database)
    await delete_group(database, original.group_id)
    patcher = create_namespace_group_access_patcher(database=database, issuer=_ISSUER)
    command = _change(view, "read")
    events = DatabaseEventStream(database)
    prior_events = await events.list_after(0, 100)

    assert await patcher.patch_group_access(original, command) == NamespaceGroupAccessFailure.GROUP_INSTANCE_CHANGED
    await groups.register_group(RegisterGroup(group_id=original.group_id))
    assert await patcher.patch_group_access(original, command) == NamespaceGroupAccessFailure.GROUP_INSTANCE_CHANGED
    other = await _instance(database, _SIBLING_ID)
    foreign = GroupInstance(group_id=original.group_id, instance_id=other.instance_id)
    missing = command.model_copy(update={"namespace_id": uuid4()})
    assert await patcher.patch_group_access(foreign, missing) == NamespaceGroupAccessFailure.GROUP_INSTANCE_CHANGED
    assert await create_filesystem_namespace_management(database=database, issuer=_ISSUER).list() == [view]
    assert [entry for entry in await events.list_after(prior_events[-1].sequence, 100) if entry.event.event_type == FILESYSTEM_DISCOVERY_CHANGED] == []


@pytest.mark.asyncio
async def test_combined_changes_reject_recreated_group_and_notify_only_on_commit(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    view, retired = await _shared(database, "none")
    sibling = await _instance(database, _SIBLING_ID)
    assert await delete_group(database, retired.group_id) == GroupDeleted()
    await create_group_management(database).register_group(RegisterGroup(group_id=retired.group_id))
    current = await _instance(database, retired.group_id)
    assert current != retired
    management = create_filesystem_namespace_management(database=database, issuer=_ISSUER)
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)
    remove = NamespaceAccessChange(**sibling.model_dump(), access="none")
    stale = NamespaceAccessChange(**retired.model_dump(), access="read")
    command = SaveSharedNamespaceDescription(
        name="Changed", description="", expected_revision=view.revision, expected_root_revision=view.root_revision,
        access_changes=[remove, stale],
    )
    assert await management.save(view.id, command) == UnknownNamespaceGroup()
    assert await management.create(CreateSharedNamespace(name="New", access_changes=[remove, stale])) == UnknownNamespaceGroup()
    assert await management.list() == [view]
    assert await events.list_after(0, 100) == before

    changes = [remove, NamespaceAccessChange(**current.model_dump(), access="read")]
    saved = await management.save(view.id, command.model_copy(update={"access_changes": changes}))
    assert saved == view.model_copy(update={
        "name": "Changed", "description": "", "revision": view.revision + 1, "root_revision": view.root_revision + 1,
        "groups": [NamespaceGroupAccess(group_id=current.group_id, access="read")],
    })
    unchanged = SaveSharedNamespace(name=saved.name, expected_revision=saved.revision, access_changes=changes)
    assert await management.save(saved.id, unchanged) == saved
    assert [entry.event.event_type for entry in await events.list_after(before[-1].sequence, 100)] == [FILESYSTEM_DISCOVERY_CHANGED]


@pytest.mark.asyncio
async def test_personal_namespace_and_missing_id_conflict_identically(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    view, group = await _shared(database, "none")
    namespaces = create_filesystem_namespaces(database=database, resolver=VerifiedIdentityResolver())
    (personal,) = await namespaces.list(snapshot("alice", _ISSUER, ()))
    patcher = create_namespace_group_access_patcher(database=database, issuer=_ISSUER)

    for namespace_id in (personal.id, uuid4(), view.root_node_id):
        command = NamespaceGroupAccessChange(namespace_id=namespace_id, expected_revision=1, access="read")
        assert await patcher.patch_group_access(group, command) == NamespaceGroupAccessFailure.FILESYSTEM_POLICY_CONFLICT


@pytest.mark.asyncio
@pytest.mark.parametrize("issuer", ["  ", "different"])
async def test_unavailable_issuer_is_rejected_only_when_patching(filesystem_runtime: PersistenceRuntime, issuer: str) -> None:
    database = filesystem_runtime.database
    view, group = await _shared(database, "none")
    patcher = create_namespace_group_access_patcher(database=database, issuer=issuer)

    assert await patcher.patch_group_access(group, _change(view, "read")) == NamespaceGroupAccessFailure.FILESYSTEM_POLICY_UNAVAILABLE
    assert await create_filesystem_namespace_management(database=database, issuer=_ISSUER).list() == [view]


@pytest.mark.asyncio
async def test_malformed_root_cannot_be_patched_even_for_a_noop(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    view, group = await _shared(database, "none")
    policy = (await _policy(database)).model_copy(update={"name": "Mismatched root"})
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await persist_policy(session, policy)
    patcher = create_namespace_group_access_patcher(database=database, issuer=_ISSUER)

    assert await patcher.patch_group_access(group, _change(view, "none")) == NamespaceGroupAccessFailure.FILESYSTEM_POLICY_UNAVAILABLE
    assert await _policy(database) == policy


@pytest.mark.asyncio
async def test_patch_rolls_back_policy_and_discovery_event_when_commit_fails(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    view, group = await _shared(database, "none")
    events = DatabaseEventStream(database)
    prior_events = await events.list_after(0, 100)
    patcher = create_namespace_group_access_patcher(database=FailingCommitDatabase(database, False), issuer=_ISSUER)

    assert await patcher.patch_group_access(group, _change(view, "read")) == NamespaceGroupAccessFailure.STORAGE_UNAVAILABLE
    assert await create_filesystem_namespace_management(database=database, issuer=_ISSUER).list() == [view]
    assert await events.list_after(0, 100) == prior_events


@pytest.mark.asyncio
async def test_group_deletion_serializes_with_new_namespace_grant(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    view, group = await _shared(database, "none")
    patcher = create_namespace_group_access_patcher(database=database, issuer=_ISSUER)

    patched, deleted = await asyncio.gather(
        patcher.patch_group_access(group, _change(view, "read")), delete_group(database, group.group_id),
    )

    if patched == "applied":
        assert deleted == GroupInUse()
        assert await _instance(database, group.group_id) == group
    else:
        assert patched == NamespaceGroupAccessFailure.GROUP_INSTANCE_CHANGED
        assert deleted == GroupDeleted()
        assert await DatabaseGroupInstanceLookup(database).find_group_instance(group.group_id) is None
    assert any(grant.principal.id == group.group_id for grant in (await _policy(database)).grants) == (patched == "applied")


@pytest.mark.asyncio
async def test_legacy_save_and_patch_contend_for_the_same_revision(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    view, group = await _shared(database, "none")
    management = create_filesystem_namespace_management(database=database, issuer=_ISSUER)
    patcher = create_namespace_group_access_patcher(database=database, issuer=_ISSUER)
    rename = SaveSharedNamespace(name="Renamed", expected_revision=view.revision)

    saved, patched = await asyncio.gather(
        management.save(view.id, rename), patcher.patch_group_access(group, _change(view, "read")),
        return_exceptions=True,
    )

    (current,) = await management.list()
    assert current.revision == view.revision + 1
    if isinstance(saved, SharedNamespaceView):
        assert patched == NamespaceGroupAccessFailure.FILESYSTEM_POLICY_STALE
        assert current == saved and current.name == "Renamed"
    else:
        assert isinstance(saved, PolicyRevisionConflict)
        assert patched == "applied"
        assert current.name == view.name
        assert NamespaceGroupAccess(group_id=group.group_id, access="read") in current.groups
