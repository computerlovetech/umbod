from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from tests.support.filesystem.namespaces import personal_directory, shared_directory
from tests.support.groups import delete_group
from tests.umbod.core.filesystem.test_verified_identity import snapshot
from tests.umbod.rest.user_catalogue.query_budget_support import CountingDatabase, QueryCounts
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.agent_tokens import CreateAgent, UpdateAgent, create_agent_credential_service
from umbod.core.credential_expiry import SystemCredentialClock
from umbod.core.filesystem import AccessGrant, NodeKind, Ownership, Permission, Principal, PrincipalType
from umbod.core.filesystem.authorization import PermissionDenied, UnresolvedIdentity, VerifiedIdentityResolver
from umbod.core.filesystem.authorization.managed import (
    ManagedFilesystemCaller, ManagedNamespaceIdentity, authorized_identity,
)
from umbod.core.filesystem.authorization.service import (
    managed_node_access, managed_share_anchors, managed_visible_nodes, resolved_permissions,
)
from umbod.core.filesystem.browsing.ports import TransactionalBrowsing
from umbod.core.filesystem.models import DirectoryInheritance, Node, NodeId, managed_principal
from umbod.core.filesystem.namespace import ROOT_ID
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceService
from umbod.core.filesystem.stores import DatabaseAccessControl, DatabaseFilesystemTransactions
from umbod.core.filesystem.stores.discovery import DatabaseFilesystemAuthorizationReader
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.filesystem.stores.schema import GRANT_PAYLOAD
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, ManagedCredential
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.core.system_settings.models import UpdateMcpFilesystemSettings
from umbod.core.system_settings.store import DatabaseSystemSettingsStore
from umbod.infrastructure import create_filesystem_browsing, create_filesystem_namespace_management


_EXPIRY = datetime(2099, 1, 1, tzinfo=UTC)
_RESOLVER = VerifiedIdentityResolver()
_ADMIN = AdministratorPrincipal(memberships=("admins",))
_TEAM = Principal(type=PrincipalType.GROUP, issuer="issuer", id="team")


@pytest.fixture
def database(filesystem_runtime: PersistenceRuntime) -> Database:
    return filesystem_runtime.database


async def _issue(database: Database) -> ManagedFilesystemCaller:
    async with database.read_session() as session:
        team = await read_group_instance(session, "team")
    assert team is not None
    service = create_agent_credential_service(database, AdministratorAccess("admins"), registry=DEFAULT_TARGET_REGISTRY)
    issued = await service.create(
        AdministratorPrincipal(memberships=("admins",)),
        CreateAgent(display_name="Bot", memberships=(team,), expires_at=_EXPIRY),
    )
    verified = await service.verify_for_public_mcp(issued.token)
    target = DEFAULT_TARGET_REGISTRY.target("agent", verified.agent_id)
    credential = ManagedCredential(target, verified.credential_id, verified.audience)
    return ManagedFilesystemCaller(credential, DEFAULT_TARGET_REGISTRY, "issuer")


async def _enable(database: Database, caller: ManagedFilesystemCaller, *, node_shares_enabled: bool) -> None:
    service = FilesystemGrantManagementService(
        database, AdministratorAccess("admins"), caller.issuer, registry=caller.registry,
    )
    target = caller.credential.target
    state = await service.read(_ADMIN, target)
    await service.replace(
        _ADMIN, target, enabled=True, node_shares_enabled=node_shares_enabled, direct=(), expected_etag=state.etag,
    )


@pytest.mark.asyncio
async def test_namespace_listing_rechecks_both_gates_and_lists_only_own_home_first(database: Database) -> None:
    root = await shared_directory(database)
    caller = await _issue(database)
    registry = DatabaseNamespaceRegistry(database)
    service = NamespaceService(registry, _RESOLVER)
    with pytest.raises(PermissionDenied):
        await service.list(caller)
    await _enable(database, caller, node_shares_enabled=False)
    visible = await service.list(caller)
    personal, shared = visible
    assert personal.kind == "personal"
    assert shared.root_node_id == root.id
    assert personal.permissions == shared.permissions == set(Permission) - {Permission.SHARE}
    foreign, = await service.list(replace(caller, issuer="foreign"))
    assert foreign.kind == "personal" and foreign.root_node_id != personal.root_node_id
    with pytest.raises(PermissionDenied):
        await service.list(replace(caller, issuer=" "))
    invalid = replace(caller.credential, audience="other")
    with pytest.raises(PermissionDenied):
        await service.list(replace(caller, credential=invalid))
    assert len(await registry.list()) == 3
    await DatabaseAccessControl(database).set_inheritance(root.id, DirectoryInheritance.INDEPENDENT)
    assert await service.list(caller) == [personal]
    await DatabaseSystemSettingsStore(database).update(UpdateMcpFilesystemSettings(mcp_filesystem_enabled=False))
    with pytest.raises(PermissionDenied):
        await service.list(caller)


@pytest.mark.asyncio
async def test_managed_identity_never_uses_human_authority_or_detaches(database: Database) -> None:
    root = await shared_directory(database)
    personal = await personal_directory(database, snapshot("alice", "issuer", ()))
    hidden = await create_filesystem_namespace_management(database=database, issuer="issuer").create(
        CreateSharedNamespace(name="Hidden"),
    )
    foreign = await create_filesystem_namespace_management(database=database, issuer="foreign").create(
        CreateSharedNamespace(name="Foreign"),
    )
    caller = await _issue(database)
    await _enable(database, caller, node_shares_enabled=False)
    assert isinstance(await _RESOLVER.resolve(caller), UnresolvedIdentity)
    with pytest.raises(PermissionDenied):
        async with authorized_identity(_RESOLVER, caller, DatabaseAccessControl(database)):
            pytest.fail("Non-transactional authority")
    visible = await NamespaceService(DatabaseNamespaceRegistry(database), _RESOLVER).list(caller)
    home, shared = visible
    assert home.kind == "personal" and shared.root_node_id == root.id
    async with DatabaseFilesystemTransactions(database).transaction() as session:
        reader = session.access_control
        nodes = session.namespace
        private = await nodes.create_node(root.id, "private", NodeKind.DIRECTORY, root.metadata)
        leaf = await nodes.create_node(private.id, "leaf", NodeKind.FILE, root.metadata)
        await reader.set_inheritance(private.id, DirectoryInheritance.INDEPENDENT)
        for node in (personal, private):
            await reader.add_grant(AccessGrant(
                node_id=node.id, principal=Principal(type=PrincipalType.GROUP, issuer="issuer", id="team"),
                permissions=set(Permission), recursive=True,
            ))
    counts = QueryCounts()
    transactions = DatabaseFilesystemTransactions(CountingDatabase(database, counts))
    async with transactions.transaction() as session:
        reader = session.access_control
        nodes = session.namespace
        async with authorized_identity(_RESOLVER, caller, reader) as identity:
            assert isinstance(identity, ManagedNamespaceIdentity)
            assert {policy.root_node_id for policy in identity.policies} == {
                home.root_node_id, root.id, personal.id, hidden.root_node_id, foreign.root_node_id,
            }
            assert not identity.principals
            assert not await managed_share_anchors(identity)
            assert identity.actor == managed_principal(caller.credential.target, caller.issuer)
            assert await resolved_permissions(identity, home.root_node_id, nodes, reader) == home.permissions
            assert Permission.WRITE in await resolved_permissions(identity, root.id, nodes, reader)
            for denied in (ROOT_ID, private.id, leaf.id, personal.id, hidden.root_node_id, foreign.root_node_id):
                assert not await resolved_permissions(identity, denied, nodes, reader)
        assert not await resolved_permissions(identity, root.id, nodes, reader)
        with pytest.raises(PermissionDenied):
            _ = identity.actor
    assert counts.sessions == counts.reads["agent_credentials"] == counts.reads["filesystem_namespaces"] == 1
    assert not counts.reads["filesystem_grants"]
    assert counts.reads["filesystem_ownership"] > 0


@asynccontextmanager
async def _managed(database: Database, caller: ManagedFilesystemCaller) -> AsyncIterator[ManagedNamespaceIdentity]:
    async with DatabaseFilesystemTransactions(database).read() as session, authorized_identity(
        _RESOLVER, caller, session.access_control,
    ) as identity:
        assert isinstance(identity, ManagedNamespaceIdentity)
        yield identity


async def _personal_grants(database: Database, caller: ManagedFilesystemCaller) -> tuple[Node, tuple[NodeId, ...]]:
    target = caller.credential.target
    direct = managed_principal(target, caller.issuer)
    other = GrantTarget(kind="service", target_id=target.target_id)
    personal = await personal_directory(database, snapshot("alice", "issuer", ()))
    foreign = await personal_directory(database, snapshot("alice", "foreign", ()))
    async with DatabaseFilesystemTransactions(database).transaction() as session:
        nodes = session.namespace
        file = await nodes.create_node(personal.id, "file", NodeKind.FILE, personal.metadata)
        hidden = await nodes.create_node(personal.id, "hidden", NodeKind.FILE, personal.metadata)
        remote = await nodes.create_node(foreign.id, "remote", NodeKind.FILE, foreign.metadata)
        for node_id, principal, rights in (
            (file.id, direct, {Permission.DISCOVER}),
            (file.id, _TEAM, {Permission.READ, Permission.DELETE, Permission.SHARE}),
            (ROOT_ID, direct, set(Permission)),
            (personal.id, direct, set(Permission)),
            (remote.id, direct, {Permission.DISCOVER}),
            (hidden.id, managed_principal(other, caller.issuer), {Permission.DISCOVER}),
            (hidden.id, managed_principal(target, "foreign"), {Permission.DISCOVER}),
            (hidden.id, direct, {Permission.WRITE}),
            (uuid4(), direct, {Permission.DISCOVER}),
        ):
            await session.access_control.add_grant(AccessGrant(
                node_id=node_id, principal=principal, permissions=rights, recursive=True,
            ))
    return file, (personal.id, file.id, hidden.id, remote.id, uuid4(), file.id)


@pytest.mark.asyncio
async def test_only_exact_local_item_sources_can_discover_personal_files(database: Database) -> None:
    await shared_directory(database)
    caller = await _issue(database)
    file, ids = await _personal_grants(database, caller)
    await _enable(database, caller, node_shares_enabled=True)
    async with _managed(database, caller) as identity:
        assert identity.principals == {managed_principal(caller.credential.target, caller.issuer), _TEAM}
        anchors = await managed_share_anchors(identity)
        assert [anchor.node for anchor in anchors] == [file]
        assert not anchors[0].parent_visible
        assert anchors[0].authority.permissions == set(Permission) - {Permission.WRITE}
        assert await managed_visible_nodes(identity, ids) == anchors * 2
        async with _managed(database, caller) as another:
            with pytest.raises(PermissionDenied):
                await managed_node_access(replace(identity, reader=another.reader), (file.id,))
        with pytest.raises(PermissionDenied):
            await managed_node_access(identity, ids)
    assert not identity.principals
    with pytest.raises(PermissionDenied):
        await managed_node_access(identity, (file.id,))
    await _enable(database, caller, node_shares_enabled=False)
    async with _managed(database, caller) as disabled:
        assert not await managed_visible_nodes(disabled, (file.id,))


async def _independent_subtree(database: Database) -> tuple[ManagedFilesystemCaller, Node, Node, list[Node]]:
    root = await shared_directory(database)
    caller = await _issue(database)
    await _enable(database, caller, node_shares_enabled=True)
    direct = managed_principal(caller.credential.target, caller.issuer)
    async with DatabaseFilesystemTransactions(database).transaction() as session:
        nodes = session.namespace
        folder = await nodes.create_node(root.id, "folder", NodeKind.DIRECTORY, root.metadata)
        private = await nodes.create_node(folder.id, "private", NodeKind.DIRECTORY, root.metadata)
        await session.access_control.set_inheritance(private.id, DirectoryInheritance.INDEPENDENT)
        for node, principal, rights, recursive in (
            (root, direct, {Permission.DISCOVER}, True),
            (folder, direct, {Permission.READ}, True),
            (private, direct, {Permission.WRITE}, False),
            (private, _TEAM, {Permission.DISCOVER, Permission.DELETE}, True),
        ):
            await session.access_control.add_grant(AccessGrant(
                node_id=node.id, principal=principal, permissions=rights, recursive=recursive,
            ))
        files = [
            await nodes.create_node(private.id, str(index), NodeKind.FILE, root.metadata)
            for index in range(40)
        ]
        await session.access_control.add_grant(AccessGrant(
            node_id=files[0].id, principal=_TEAM, permissions={Permission.SHARE}, recursive=False,
        ))
    return caller, folder, private, files


@pytest.mark.asyncio
async def test_independent_directory_resets_namespace_and_recursive_acl_before_local_grants(database: Database) -> None:
    caller, folder, private, files = await _independent_subtree(database)
    counts = QueryCounts()
    async with _managed(CountingDatabase(database, counts), caller) as identity:
        entries = await managed_node_access(identity, (private.id, *(file.id for file in files)))
        assert [entry.node for entry in entries] == [private, *files]
        assert entries[0].authority.permissions == {Permission.DISCOVER, Permission.WRITE, Permission.DELETE}
        assert all(entry.authority.zone == private.id and entry.parent_visible for entry in entries)
        assert entries[1].authority.permissions == {Permission.DISCOVER, Permission.DELETE, Permission.SHARE}
        assert all(entry.authority.permissions == {Permission.DISCOVER, Permission.DELETE} for entry in entries[2:])
        assert counts.reads["filesystem_grants"] == counts.reads["filesystem_directory_boundaries"] == 1
        assert counts.reads["agent_credentials"] == counts.reads["filesystem_namespaces"] == 1
        assert counts.reads["filesystem_ownership"] == 1
        assert {anchor.node.id for anchor in await managed_share_anchors(identity)} == {folder.id, private.id, files[0].id}


@pytest.mark.asyncio
async def test_recreated_group_denies_stale_membership_and_repair_keeps_only_direct_rights(database: Database) -> None:
    await create_group_management(database).register_group(RegisterGroup(group_id="team"))
    caller = await _issue(database)
    await _enable(database, caller, node_shares_enabled=True)
    target = caller.credential.target
    personal = await personal_directory(database, snapshot("alice", "issuer", ()))
    await delete_group(database, "team")
    await create_group_management(database).register_group(RegisterGroup(group_id="team"))
    async with DatabaseFilesystemTransactions(database).transaction() as session:
        file = await session.namespace.create_node(personal.id, "file", NodeKind.FILE, personal.metadata)
        for principal, right in ((_TEAM, Permission.READ), (managed_principal(target, "issuer"), Permission.DISCOVER)):
            await session.access_control.add_grant(AccessGrant(
                node_id=file.id, principal=principal, permissions={right}, recursive=False,
            ))
    with pytest.raises(PermissionDenied):
        async with _managed(database, caller):
            pytest.fail("Recreated group accepted stale membership")
    service = create_agent_credential_service(database, AdministratorAccess("admins"), registry=DEFAULT_TARGET_REGISTRY)
    await service.update(_ADMIN, UpdateAgent(
        agent_id=target.target_id, display_name="Bot", memberships=(), expected_revision=1,
    ))
    async with _managed(database, caller) as identity:
        access, = await managed_node_access(identity, (file.id,))
        assert access.authority.permissions == {Permission.DISCOVER}


@pytest.mark.asyncio
async def test_expiry_on_browse_exit_denies_completed_read_and_next_operation(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = await shared_directory(database)
    caller = await _issue(database)
    await _enable(database, caller, node_shares_enabled=False)
    browsing = create_filesystem_browsing(database=database, resolver=_RESOLVER)

    def expired_now(self: SystemCredentialClock) -> datetime:
        return _EXPIRY

    async def read_then_expire() -> None:
        assert isinstance(browsing, TransactionalBrowsing)
        async with browsing.session(caller) as view:
            assert (await view.get_node(root.id)).id == root.id
            monkeypatch.setattr(SystemCredentialClock, "now", expired_now)

    with pytest.raises(PermissionDenied):
        await read_then_expire()
    assert SystemCredentialClock().now() == _EXPIRY
    with pytest.raises(PermissionDenied):
        await browsing.get_node(caller, root.id)


@pytest.mark.asyncio
async def test_expiry_before_commit_rolls_back_managed_mutation(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = await shared_directory(database)
    caller = await _issue(database)
    await _enable(database, caller, node_shares_enabled=False)
    transactions = DatabaseFilesystemTransactions(database)

    def expired_now(self: SystemCredentialClock) -> datetime:
        return _EXPIRY

    async def create_then_expire() -> None:
        async with transactions.transaction() as session, authorized_identity(
            _RESOLVER, caller, session.access_control,
        ):
            await session.namespace.create_node(root.id, "late", NodeKind.FILE, root.metadata)
            monkeypatch.setattr(SystemCredentialClock, "now", expired_now)

    with pytest.raises(PermissionDenied):
        await create_then_expire()
    assert SystemCredentialClock().now() == _EXPIRY
    async with transactions.transaction() as session:
        assert not await session.namespace.list_children(root.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("unsupported", [Permission.DELETE, Permission.SHARE])
async def test_legacy_managed_grant_is_inert_even_when_recursive(database: Database, unsupported: Permission) -> None:
    await shared_directory(database)
    caller = await _issue(database)
    await _enable(database, caller, node_shares_enabled=True)
    home = await personal_directory(database, snapshot("alice", "issuer", ()))
    async with DatabaseFilesystemTransactions(database).transaction() as session:
        folder = await session.namespace.create_node(home.id, "private", NodeKind.DIRECTORY, home.metadata)
        child = await session.namespace.create_node(folder.id, "child", NodeKind.FILE, home.metadata)
        current = AccessGrant(
            node_id=folder.id, principal=managed_principal(caller.credential.target, caller.issuer),
            permissions={Permission.DISCOVER, Permission.WRITE, unsupported}, recursive=True,
        )
        historical = GRANT_PAYLOAD.codec.decode(current.model_dump(mode="json", exclude={"rights_version"}))
        await session.access_control.add_grant(historical)
    async with _managed(database, caller) as identity:
        assert await managed_share_anchors(identity) == []
        assert await managed_visible_nodes(identity, (folder.id, child.id)) == []
    snapshots = DatabaseFilesystemAuthorizationReader(database)
    assert not (await snapshots.read()).grants
    await DatabaseAccessControl(database).add_grant(current)
    projected, = (await snapshots.read()).grants
    assert projected.permissions == current.permissions and projected.recursive
    async with _managed(database, caller) as identity:
        anchor, = await managed_share_anchors(identity)
        assert anchor.node == folder
        descendant, = await managed_node_access(identity, (child.id,))
        assert descendant.authority.permissions == anchor.authority.permissions == current.permissions


@pytest.mark.asyncio
async def test_personal_policy_requires_matching_root_ownership_even_for_access_by_id(database: Database) -> None:
    await shared_directory(database)
    caller = await _issue(database)
    await _enable(database, caller, node_shares_enabled=False)
    home, _ = await NamespaceService(DatabaseNamespaceRegistry(database), _RESOLVER).list(caller)
    async with DatabaseFilesystemTransactions(database).transaction() as session:
        root = await session.namespace.get_node(home.root_node_id)
        child = await session.namespace.create_node(root.id, "file", NodeKind.FILE, root.metadata)
    async with _managed(database, caller) as identity:
        entry, = await managed_node_access(identity, (child.id,))
        assert entry.authority.permissions == set(Permission)
        actor = identity.actor
    impostor = Principal(type=PrincipalType.USER, issuer=actor.issuer, id=actor.id)
    await DatabaseAccessControl(database).set_owner(Ownership(node_id=root.id, owner=impostor))
    async with _managed(database, caller) as identity:
        with pytest.raises(PermissionDenied):
            await managed_node_access(identity, (child.id,))


@pytest.mark.asyncio
async def test_ownership_survives_item_opt_out_without_becoming_a_share_anchor(database: Database) -> None:
    caller, _, private, files = await _independent_subtree(database)
    actor = managed_principal(caller.credential.target, caller.issuer)
    async with DatabaseFilesystemTransactions(database).transaction() as session:
        await session.access_control.set_owner(Ownership(node_id=files[0].id, owner=actor))
        await session.access_control.set_owner(Ownership(
            node_id=files[1].id, owner=Principal(type=PrincipalType.USER, issuer=actor.issuer, id=actor.id),
        ))
    async with _managed(database, caller) as identity:
        assert files[0].id not in {anchor.node.id for anchor in await managed_share_anchors(identity)}
    await _enable(database, caller, node_shares_enabled=False)
    for count in (1, 40):
        counts = QueryCounts()
        async with _managed(CountingDatabase(database, counts), caller) as identity:
            entry, = await managed_visible_nodes(identity, tuple(file.id for file in files[:count]))
            assert entry.node == files[0] and not entry.parent_visible
            assert entry.authority.zone == private.id and entry.authority.permissions == set(Permission)
            assert counts.reads["filesystem_ownership"] == counts.reads["filesystem_directory_boundaries"] == 1
            assert not counts.reads["filesystem_grants"]
