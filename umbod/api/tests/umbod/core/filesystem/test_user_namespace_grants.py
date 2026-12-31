from dataclasses import dataclass
from datetime import datetime, timezone

import pytest
import pytest_asyncio

from tests.support.explicit_group_grants import register_group_instance
from tests.support.filesystem.managed_grants import ACCESS, ADMIN, ISSUER, shared_namespace
from tests.umbod.core.filesystem.test_authorized_content import stream
from tests.umbod.core.filesystem.test_verified_identity import snapshot
from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem import AccessGrant, NodeMetadata, Permission, Principal, PrincipalType
from umbod.core.filesystem.authorization import AuthorizationService, PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.authorization.binding import TransferAuthority
from umbod.core.filesystem.models import DirectoryInheritance
from umbod.core.filesystem.uploads import SystemUploadClock
from umbod.core.filesystem.uploads.models import NoExpectedChecksum
from umbod.core.filesystem.namespaces import NamespaceAccessChange, SharedNamespaceView
from umbod.core.filesystem.namespaces.models import NamespaceAssignment, NamespaceLevel
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService, FilesystemGrantSnapshot, InvalidFilesystemGrant
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import configured_identities
from umbod.core.identity_directory.models import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory, read_observed_user
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.infrastructure import (
    InMemoryContentConfig, create_content_driver, create_filesystem_uploads, create_namespace_driver,
    create_access_control_driver, create_filesystem_access, create_filesystem_browsing,
    create_filesystem_creation, create_filesystem_explorer, create_filesystem_namespaces,
)


pytestmark = pytest.mark.asyncio
_REGISTRY = configured_identities(ISSUER).registry
_RESOLVER = VerifiedIdentityResolver(registry=_REGISTRY)
_METADATA = NodeMetadata(content_type="text/plain", attributes={})
_ACTOR = Principal(type=PrincipalType.USER, issuer=ISSUER, id="alice")


def _caller(*groups: str) -> CallerSnapshot:
    return snapshot("alice", ISSUER, groups).model_copy(update={"direct_grants_allowed": True})


@dataclass(frozen=True)
class _Grants:
    database: Database
    service: FilesystemGrantManagementService
    target: GrantTarget
    namespace: SharedNamespaceView

    async def set_access(self, access: NamespaceLevel) -> FilesystemGrantSnapshot:
        state = await self.service.read(ADMIN, self.target)
        direct = () if access == "none" else (NamespaceAssignment(namespace_id=self.namespace.id, access=access),)
        return await self.service.replace(
            ADMIN, self.target, expected_etag=state.etag, enabled=True, node_shares_enabled=True, direct=direct,
        )


@pytest_asyncio.fixture
async def grants(filesystem_runtime: PersistenceRuntime) -> _Grants:
    database = filesystem_runtime.database
    await DatabaseIdentityDirectory(database).observe(IdentityObservation(
        issuer=ISSUER, subject="alice", claim="groups", groups=("writers",), name="Alice", email="alice@example.test",
        email_verification="verified", observed_at=datetime.now(timezone.utc),
    ))
    async with database.read_session() as session:
        observed = await read_observed_user(session, ISSUER, "alice")
    assert observed is not None
    writers = await register_group_instance(database, "writers")
    shared = await shared_namespace(database, "Team", NamespaceAccessChange(**writers.model_dump(), access="read_write"))
    service = FilesystemGrantManagementService(database, ACCESS, ISSUER, registry=_REGISTRY)
    return _Grants(database, service, _REGISTRY.target("user", observed.user_id), shared)


async def test_direct_grant_downgrade_and_removal_apply_to_roots_and_descendants(grants: _Grants) -> None:
    database = grants.database
    roots = create_filesystem_namespaces(database=database, resolver=_RESOLVER)
    browsing = create_filesystem_browsing(database=database, resolver=_RESOLVER)
    creation = create_filesystem_creation(database=database, resolver=_RESOLVER)
    explorer = create_filesystem_explorer(database=database, resolver=_RESOLVER)
    metadata = create_filesystem_access(database=database, resolver=_RESOLVER)
    root = grants.namespace.root_node_id
    folder = await creation.create_directory(snapshot("bob", ISSUER, ("writers",)), root, "folder", _METADATA)
    caller = _caller()
    restricted = snapshot("alice", ISSUER, ())
    [home] = await roots.list(restricted)
    await grants.set_access("read_write")
    assert await roots.list(restricted) == [home]
    with pytest.raises(PermissionDenied):
        await browsing.get_node(restricted, folder.id)
    same_home, team = await roots.list(caller)
    assert same_home == home and team.id == grants.namespace.id and Permission.WRITE in team.permissions
    decisions = AuthorizationService(
        _RESOLVER, create_namespace_driver(database=database), create_access_control_driver(database=database),
    )
    assert (await decisions.decide(caller, folder.id, Permission.WRITE)).allowed
    assert (await browsing.get_node(caller, root)).id == root
    assert [entry.id for entry in await browsing.list_children(caller, root)] == [folder.id]
    created = await creation.create_file(caller, folder.id, "mine", _METADATA)
    owner = await create_access_control_driver(database=database).get_owner(created.id)
    assert owner.owner == _ACTOR
    [location] = await metadata.nodes_by_id(caller, (folder.id,))
    assert location.visible_to.type == "namespace" and location.permissions.can_write
    state = await grants.set_access("read")
    assert not state.namespaces[0].inherited and state.namespaces[0].effective == "read"
    assert not (await decisions.decide(caller, folder.id, Permission.WRITE)).allowed
    _, team = await roots.list(caller)
    assert team.permissions == {Permission.DISCOVER, Permission.READ}
    result = await explorer.browse_node(caller, root)
    assert [entry.id for entry in result.entries] == [folder.id]
    assert all(not capability.create_directory for capability in result.capabilities)
    with pytest.raises(PermissionDenied):
        await creation.create_file(caller, folder.id, "denied", _METADATA)
    writer = _caller("writers")
    assert Permission.WRITE in (await roots.list(writer))[1].permissions
    await grants.set_access("none")
    assert await roots.list(caller) == [home]
    with pytest.raises(PermissionDenied):
        await browsing.get_node(caller, folder.id)
    assert (await browsing.get_node(caller, created.id)).id == created.id
    await creation.create_file(writer, folder.id, "still-writable", _METADATA)


async def test_direct_rights_stop_at_independent_directories_and_preserve_user_acls(grants: _Grants) -> None:
    database = grants.database
    await grants.set_access("read_write")
    creation = create_filesystem_creation(database=database, resolver=_RESOLVER)
    explorer = create_filesystem_explorer(database=database, resolver=_RESOLVER)
    root = grants.namespace.root_node_id
    bob = snapshot("bob", ISSUER, ("writers",))
    folder = await creation.create_directory_with_inheritance(
        bob, root, "independent", _METADATA, DirectoryInheritance.INDEPENDENT,
    )
    file = await creation.create_file(bob, folder.id, "private", _METADATA)
    assert not (await explorer.browse_node(_caller(), root)).entries
    with pytest.raises(PermissionDenied):
        await explorer.browse_node(_caller(), file.id)
    await create_access_control_driver(database=database).add_grant(AccessGrant(
        node_id=folder.id, principal=_ACTOR, permissions={Permission.DISCOVER, Permission.READ}, recursive=True,
    ))
    result = await explorer.browse_node(_caller(), folder.id)
    assert [entry.id for entry in result.entries] == [file.id]
    with pytest.raises(PermissionDenied):
        await creation.create_file(_caller(), folder.id, "denied", _METADATA)


async def test_user_node_sharing_cannot_be_disabled_by_namespace_replacement(grants: _Grants) -> None:
    state = await grants.set_access("read")
    assert state.node_shares_enabled and not state.node_share_control
    assert state.enabled and not state.requires_opt_in
    with pytest.raises(InvalidFilesystemGrant, match="Invalid node shares opt-in"):
        await grants.service.replace(
            ADMIN, grants.target, expected_etag=state.etag, enabled=True, node_shares_enabled=False, direct=(),
        )
    assert await grants.service.read(ADMIN, grants.target) == state


async def test_delegated_upload_reauthorizes_direct_rights_before_transfer_and_completion(grants: _Grants) -> None:
    uploads = create_filesystem_uploads(
        database=grants.database, resolver=_RESOLVER, clock=SystemUploadClock(),
        content=create_content_driver(InMemoryContentConfig(type="inmemory")), max_upload_bytes=100,
    )
    authority = TransferAuthority(registry=_REGISTRY, issuer=ISSUER)
    await grants.set_access("read_write")
    issued = await uploads.begin_delegated(
        _caller(), grants.namespace.root_node_id, "uploaded", _METADATA, 2, NoExpectedChecksum(),
    )
    await grants.set_access("read")
    with pytest.raises(PermissionDenied):
        await uploads.put_delegated(issued.session.id, issued.token, "text/plain", stream(b"ok"), authority=authority)
    await grants.set_access("read_write")
    await uploads.put_delegated(issued.session.id, issued.token, "text/plain", stream(b"ok"), authority=authority)
    await grants.set_access("none")
    with pytest.raises(PermissionDenied):
        await uploads.complete_verified(_caller(), issued.session.id)
