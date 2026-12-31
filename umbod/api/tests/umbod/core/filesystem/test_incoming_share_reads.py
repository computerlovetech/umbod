from contextlib import AbstractAsyncContextManager

import pytest

from tests.support.explicit_group_grants import register_group_instance
from umbod.core.filesystem import AccessGrant, NodeKind, NodeMetadata, Permission, Principal, PrincipalType
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.persistence import DatabaseSession, PersistenceRuntime, TransactionMode
from umbod.infrastructure import (
    create_access_control_driver, create_filesystem_access, create_filesystem_browsing,
    create_filesystem_creation, create_namespace_driver,
)

from tests.support.filesystem.namespaces import personal_directory
from tests.umbod.core.filesystem.test_verified_identity import snapshot
from tests.umbod.rest.user_catalogue.query_budget_support import CountingDatabase, QueryCounts


class IncomingShareReadAudit(CountingDatabase):
    def session(self, *, mode: TransactionMode) -> AbstractAsyncContextManager[DatabaseSession]:
        raise AssertionError("Incoming share discovery must not use a write-capable session")


@pytest.mark.asyncio
async def test_incoming_share_list_uses_one_read_only_snapshot(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    home = await personal_directory(database, snapshot("alice", "issuer", ()))
    node = await create_namespace_driver(database=database).create_node(
        home.id, "shared.txt", NodeKind.FILE, NodeMetadata(content_type={}, attributes={}),
    )
    bob = Principal(type=PrincipalType.USER, issuer="issuer", id="bob")
    await create_access_control_driver(database=database).add_grant(AccessGrant(
        node_id=node.id, principal=bob, permissions={Permission.DISCOVER, Permission.READ}, recursive=False,
    ))
    counts = QueryCounts()
    service = create_filesystem_access(database=IncomingShareReadAudit(database, counts), resolver=VerifiedIdentityResolver())

    incoming = await service.list_shared_with_me(snapshot("bob", "issuer", ()))

    assert [item.id for item in incoming] == [node.id]
    assert counts.sessions == 1
    assert counts.writes == {}


@pytest.mark.asyncio
async def test_recursive_grant_lists_only_explicit_targets(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    owner = snapshot("alice", "issuer", ())
    guest = snapshot("bob", "issuer", ("team",))
    home = await personal_directory(database, owner)
    resolver = VerifiedIdentityResolver()
    creation = create_filesystem_creation(database=database, resolver=resolver)
    folder = await creation.create_directory(owner, home.id, "shared", home.metadata)
    child = await creation.create_directory(owner, folder.id, "inherited", home.metadata)
    await register_group_instance(database, "team")
    await create_access_control_driver(database=database).add_grant(AccessGrant(
        node_id=folder.id, principal=Principal(type=PrincipalType.GROUP, issuer="issuer", id="team"),
        permissions={Permission.DISCOVER, Permission.READ}, recursive=True,
    ))
    browsing = create_filesystem_browsing(database=database, resolver=resolver)
    access = create_filesystem_access(database=database, resolver=resolver)

    assert [item.id for item in await browsing.list_children(guest, folder.id)] == [child.id]
    assert [item.id for item in await access.list_shared_with_me(guest)] == [folder.id]


@pytest.mark.asyncio
async def test_matching_user_and_group_grants_deduplicate_and_exclude_owned_nodes(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    owner = snapshot("alice", "issuer", ("team",))
    guest = snapshot("bob", "issuer", ("team",))
    home = await personal_directory(database, owner)
    resolver = VerifiedIdentityResolver()
    creation = create_filesystem_creation(database=database, resolver=resolver)
    folder = await creation.create_directory(owner, home.id, "shared", home.metadata)
    policies = create_access_control_driver(database=database)
    await register_group_instance(database, "team")
    for kind, subject in ((PrincipalType.USER, "bob"), (PrincipalType.GROUP, "team")):
        await policies.add_grant(AccessGrant(
            node_id=folder.id, principal=Principal(type=kind, issuer="issuer", id=subject),
            permissions={Permission.DISCOVER, Permission.READ}, recursive=True,
        ))
    access = create_filesystem_access(database=database, resolver=resolver)

    assert [item.id for item in await access.list_shared_with_me(guest)] == [folder.id]
    assert not await access.list_shared_with_me(owner)
