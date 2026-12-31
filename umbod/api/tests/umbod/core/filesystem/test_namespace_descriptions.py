from uuid import UUID

import pytest

from umbod.core.filesystem import NodeMetadata
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.filesystem.errors import PolicyConflict, PolicyRevisionConflict, StorageFailure
from umbod.core.filesystem.namespace import ROOT_ID
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceAccessChange, NamespaceGroupAccess, SaveNamespaceDescription, SaveNamespaceMetadata, SaveSharedNamespace, SaveSharedNamespaceDescription, UnknownNamespaceGroup
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from tests.support.explicit_group_grants import register_group_instance
from tests.support.filesystem.namespaces import namespace_access
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.filesystem.updates import MetadataChanges, NodeChanges, NodeUpdateService
from umbod.core.persistence import DatabaseSession
from umbod.core.filesystem.namespaces import NamespacePolicy
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import create_access_control_driver, create_filesystem_namespace_management, create_filesystem_namespaces, create_filesystem_transactions, create_namespace_driver
from tests.umbod.core.filesystem.test_namespaces import legacy_shared, shared
from tests.umbod.core.filesystem.test_verified_identity import snapshot


@pytest.mark.asyncio
async def test_metadata_saves_preserve_current_authority_and_reject_stale_revisions(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    management = create_filesystem_namespace_management(database=database, issuer="issuer")
    original = await shared(database)
    readers = await register_group_instance(database, "readers")
    groups = [*original.groups, NamespaceGroupAccess(group_id="readers", access="read")]
    assigned = await management.save(original.id, SaveSharedNamespace(
        name=original.name, access_changes=[NamespaceAccessChange(**readers.model_dump(), access="read")], expected_revision=original.revision,
    ))
    registry = DatabaseNamespaceRegistry(database)
    access = create_access_control_driver(database=database)
    before, = await registry.list()
    owner = await access.get_owner(original.root_node_id)
    with pytest.raises(PolicyRevisionConflict):
        await management.save(original.id, SaveNamespaceMetadata(name="Stale", expected_revision=original.revision))
    assert await registry.list() == [before]

    renamed = await management.save(original.id, SaveNamespaceMetadata(name="Renamed", expected_revision=assigned.revision))
    assert renamed.groups == groups
    assert renamed.root_revision == assigned.root_revision + 1
    edit = SaveNamespaceDescription(
        name="Edited", description="Updated", expected_revision=renamed.revision,
        expected_root_revision=renamed.root_revision,
    )
    with pytest.raises(PolicyRevisionConflict):
        await management.save(original.id, edit.model_copy(update={"expected_root_revision": assigned.root_revision}))
    assert await management.list() == [renamed]
    saved = await management.save(original.id, edit)
    assert saved.groups == groups and saved.description == "Updated"
    assert saved.root_revision == renamed.root_revision + 1
    assert await management.list() == [saved]
    after, = await registry.list()
    assert after.policy == before.policy.model_copy(update={"name": "Edited", "revision": before.policy.revision + 2})
    assert await access.get_owner(original.root_node_id) == owner


@pytest.mark.asyncio
async def test_create_description_is_canonical_root_metadata(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    management = create_filesystem_namespace_management(database=database, issuer="issuer")
    view = await management.create(CreateSharedNamespace(name="Described", description="Team reference"))
    root = await create_namespace_driver(database=database).get_node(view.root_node_id)
    assert root.metadata.attributes == {"description": "Team reference"}
    assert view.description == "Team reference" and view.root_revision == root.revision
    assert await management.list() == [view]


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [True, False])
async def test_description_edit_and_clear_preserve_placement_and_unrelated_metadata(filesystem_runtime: PersistenceRuntime, legacy: bool) -> None:
    database = filesystem_runtime.database
    original = await legacy_shared(database) if legacy else await shared(database)
    namespace = create_namespace_driver(database=database)
    root = await namespace.get_node(original.root_node_id)
    root = await namespace.update_metadata(root.id, metadata=NodeMetadata(content_type="custom/type", attributes={"other": "retained"}), expected_revision=root.revision)
    management = create_filesystem_namespace_management(database=database, issuer="issuer")
    old = (await management.list())[0]
    assert old.description == "" and old.root_revision == root.revision
    saved = await management.save(old.id, SaveSharedNamespaceDescription(name=old.name, expected_revision=old.revision, description="New", expected_root_revision=old.root_revision))
    updated = await namespace.get_node(root.id)
    assert updated.parent_id == root.parent_id
    assert updated.metadata == NodeMetadata(content_type="custom/type", attributes={"other": "retained", "description": "New"})
    assert saved.root_revision == root.revision + 1
    omitted = await management.save(saved.id, SaveSharedNamespace(name=saved.name, access_changes=[], expected_revision=saved.revision))
    assert omitted == saved
    assert omitted.description == "New" and omitted.root_revision == saved.root_revision
    assert await namespace.get_node(root.id) == updated
    cleared = await management.save(saved.id, SaveSharedNamespaceDescription(name=saved.name, expected_revision=omitted.revision, description="", expected_root_revision=omitted.root_revision))
    final = await namespace.get_node(root.id)
    assert final.metadata == root.metadata and final.parent_id == root.parent_id
    assert cleared.description == "" and cleared.root_revision == updated.revision + 1
    if legacy:
        assert final.parent_id == ROOT_ID


@pytest.mark.asyncio
async def test_ordinary_root_metadata_edit_invalidates_admin_revision_without_changing_policy(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    original = await shared(database)
    caller = snapshot("alice", "issuer", ("team",))
    updates = NodeUpdateService(VerifiedIdentityResolver(), create_filesystem_transactions(database=database))
    edited = await updates.update_node(caller, original.root_node_id, NodeChanges(metadata=MetadataChanges(content_type="text/plain", attributes={"description": "Member edit", "other": "kept"})).to_core_patch(), expected_revision=original.root_revision)
    management = create_filesystem_namespace_management(database=database, issuer="issuer")
    with pytest.raises(PolicyRevisionConflict):
        await management.save(original.id, SaveSharedNamespaceDescription(name="Stale rename", expected_revision=original.revision, description="Stale description", expected_root_revision=original.root_revision))
    current = (await management.list())[0]
    assert current.name == original.name and current.groups == original.groups and current.revision == original.revision
    assert current.description == "Member edit" and current.root_revision == edited.revision
    listed = await create_filesystem_namespaces(database=database, resolver=VerifiedIdentityResolver()).list(caller)
    assert next(entry for entry in listed if entry.id == original.id).description == current.description
    renamed = await management.save(original.id, SaveSharedNamespaceDescription(name="Combined", expected_revision=current.revision, description="Admin edit", expected_root_revision=current.root_revision))
    root = await create_namespace_driver(database=database).get_node(original.root_node_id)
    assert root.name == renamed.name and root.metadata.attributes == {"description": "Admin edit", "other": "kept"}
    assert root.revision == renamed.root_revision == edited.revision + 1


@pytest.mark.asyncio
async def test_policy_write_failure_rolls_back_combined_root_update(filesystem_runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    database = filesystem_runtime.database
    view = await shared(database)
    namespace = create_namespace_driver(database=database)
    root = await namespace.get_node(view.root_node_id)
    management = create_filesystem_namespace_management(database=database, issuer="issuer")

    async def fail_policy_write(session: DatabaseSession, policy: NamespacePolicy) -> None:
        raise RuntimeError("Storage unavailable")

    monkeypatch.setattr("umbod.core.filesystem.stores.namespaces.persist_policy", fail_policy_write)
    with pytest.raises(StorageFailure, match="Filesystem persistence failed"):
        await management.save(view.id, SaveSharedNamespaceDescription(name="Changed", expected_revision=view.revision, description="Changed description", expected_root_revision=view.root_revision))
    assert await management.list() == [view]
    assert await namespace.get_node(root.id) == root


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["groups", "name", "policy_revision", "root_revision"])
async def test_failed_combined_save_preserves_name_grants_description_and_revisions(filesystem_runtime: PersistenceRuntime, failure: str) -> None:
    database = filesystem_runtime.database
    view = await shared(database)
    namespace = create_namespace_driver(database=database)
    root = await namespace.get_node(view.root_node_id)
    assert isinstance(root.parent_id, UUID)
    await namespace.create_node(root.parent_id, "Occupied", root.kind, root.metadata)
    management = create_filesystem_namespace_management(database=database, issuer="issuer")
    changes = [await namespace_access(database, "team", "none")]
    if failure == "groups":
        changes.append(NamespaceAccessChange(group_id="missing", instance_id="a" * 32, access="read"))
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)
    command = SaveSharedNamespaceDescription(
        name="Occupied" if failure == "name" else "Changed", description="Changed description",
        access_changes=changes, expected_revision=2 if failure == "policy_revision" else 1,
        expected_root_revision=root.revision + (failure == "root_revision"),
    )
    if failure == "groups":
        assert await management.save(view.id, command) == UnknownNamespaceGroup()
    else:
        error = PolicyConflict if failure == "name" else PolicyRevisionConflict
        with pytest.raises(error):
            await management.save(view.id, command)
    assert await events.list_after(0, 100) == before
    assert await management.list() == [view]
    assert await namespace.get_node(root.id) == root
