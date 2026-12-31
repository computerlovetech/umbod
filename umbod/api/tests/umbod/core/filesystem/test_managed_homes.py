import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.umbod.core.filesystem.browsing.exploration.test_browse_read_budget import ReadOnlyAuditDatabase
from tests.umbod.core.filesystem.test_verified_identity import snapshot
from tests.umbod.rest.user_catalogue.query_budget_support import CountingDatabase, QueryCounts
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.agent_tokens import (
    CreateAgent, DeleteAgentCredential, RotateAgentCredential, create_agent_credential_service,
)
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem.authorization import PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.filesystem.errors import MissingNode
from umbod.core.filesystem.models import (
    SYSTEM_ROOT_OWNER, AccessGrant, DirectoryInheritance, NodeKind, NodeMetadata, Ownership,
    Permission, Principal, PrincipalType, managed_principal,
)
from umbod.core.filesystem.namespace import ROOT_ID
from umbod.core.filesystem.namespaces import NamespacePolicy
from umbod.core.filesystem.stores.namespaces import persist_policy
from umbod.core.filesystem.stores.schema import NODE_ID, NODE_TABLE
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService
from umbod.core.group_grants.lifecycle import delete_target_grants_in_session
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, ManagedCredential
from umbod.core.persistence import Database, DatabaseSession, DeleteQuery, Equals, PersistenceRuntime, TransactionMode
from umbod.infrastructure import (
    create_access_control_driver, create_filesystem_browsing, create_filesystem_homes,
    create_filesystem_namespaces, create_namespace_driver,
)


pytestmark = pytest.mark.asyncio
_ACCESS = AdministratorAccess("admins")
_ADMIN = AdministratorPrincipal(memberships=("admins",))
_RESOLVER = VerifiedIdentityResolver()


@pytest.fixture
def database(filesystem_runtime: PersistenceRuntime) -> Database:
    return filesystem_runtime.database


async def _enable(database: Database, caller: ManagedFilesystemCaller) -> None:
    service = FilesystemGrantManagementService(database, _ACCESS, caller.issuer, registry=caller.registry)
    target = caller.credential.target
    state = await service.read(_ADMIN, target)
    await service.replace(
        _ADMIN, target, enabled=True, node_shares_enabled=False, direct=(), expected_etag=state.etag,
    )


@pytest_asyncio.fixture
async def account(database: Database) -> ManagedFilesystemCaller:
    credentials = create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    issued = await credentials.create(
        _ADMIN, CreateAgent(display_name="Bot", memberships=(), expires_at=NeverExpires.NEVER),
    )
    verified = await credentials.verify_for_public_mcp(issued.token)
    target = DEFAULT_TARGET_REGISTRY.target("agent", verified.agent_id)
    credential = ManagedCredential(target, verified.credential_id, verified.audience)
    caller = ManagedFilesystemCaller(credential, DEFAULT_TARGET_REGISTRY, "issuer")
    await _enable(database, caller)
    return caller


async def test_revocation_before_cold_write_prevents_provisioning(
    database: Database, account: ManagedFilesystemCaller,
) -> None:
    credentials = create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)

    class RevokingDatabase(CountingDatabase):
        @asynccontextmanager
        async def session(self, *, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
            assert mode == TransactionMode.SERIALIZED_WRITE
            assert await credentials.revoke(_ADMIN, account.credential.target.target_id)
            async with self.database.session(mode=mode) as session:
                yield session

    homes = create_filesystem_homes(database=RevokingDatabase(database, QueryCounts()), resolver=_RESOLVER)
    with pytest.raises(PermissionDenied):
        await homes.get_or_provision(account)
    assert not await create_access_control_driver(database=database).list_namespace_policies()
    assert not await create_namespace_driver(database=database).list_children(ROOT_ID)


async def test_warm_inventory_reads_the_credential_policy_and_home_owner_once(
    database: Database, account: ManagedFilesystemCaller,
) -> None:
    cold = await create_filesystem_namespaces(database=database, resolver=_RESOLVER).list(account)
    personal, = cold
    assert personal.kind == "personal"
    counts = QueryCounts()
    audit = ReadOnlyAuditDatabase(database, counts)
    warm = await create_filesystem_namespaces(database=audit, resolver=_RESOLVER).list(account)
    assert warm == cold
    assert counts.sessions == counts.reads["agent_credentials"] == 1
    assert counts.reads["filesystem_namespaces"] == counts.reads["filesystem_ownership"] == 1


async def test_typed_homes_converge_and_survive_rotation_without_warm_writes(
    database: Database, account: ManagedFilesystemCaller,
) -> None:
    actor = managed_principal(account.credential.target, account.issuer)
    user = snapshot(actor.id, actor.issuer, ())
    homes = create_filesystem_homes(database=database, resolver=_RESOLVER)
    namespaces = create_filesystem_namespaces(database=database, resolver=_RESOLVER)
    first, second, human, listed = await asyncio.gather(
        homes.get_or_provision(account), namespaces.list(account), homes.get_or_provision(user), namespaces.list(user),
    )
    assert first.id == second[0].root_node_id != human.id == listed[0].root_node_id
    assert second[0].permissions == set(Permission) - {Permission.SHARE}
    assert len(await create_namespace_driver(database=database).list_children(ROOT_ID)) == 2

    credentials = create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    issued = await credentials.rotate(
        _ADMIN, RotateAgentCredential(agent_id=account.credential.target.target_id, expires_at=NeverExpires.NEVER),
    )
    rotated = replace(account, credential=replace(account.credential, credential_id=issued.metadata.credential_id))
    audit = ReadOnlyAuditDatabase(database, QueryCounts())
    warm = create_filesystem_homes(database=audit, resolver=_RESOLVER)
    with pytest.raises(PermissionDenied):
        await warm.get_or_provision(account)
    assert await warm.get_or_provision(rotated) == first
    assert await warm.get_or_provision(user) == human
    assert await create_filesystem_namespaces(database=audit, resolver=_RESOLVER).list(rotated) == second


@pytest.mark.parametrize("damage", ["missing", "owner", "independent", "duplicate"])
async def test_invalid_managed_binding_never_replaces_or_adopts(
    database: Database, account: ManagedFilesystemCaller, damage: str,
) -> None:
    homes = create_filesystem_homes(database=database, resolver=_RESOLVER)
    root = await homes.get_or_provision(account)
    access = create_access_control_driver(database=database)
    policy, = await access.list_namespace_policies()
    if damage == "owner":
        await access.set_owner(Ownership(node_id=root.id, owner=SYSTEM_ROOT_OWNER))
    elif damage == "independent":
        await access.set_inheritance(root.id, DirectoryInheritance.INDEPENDENT)
    else:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            if damage == "missing":
                await session.delete(NODE_TABLE, DeleteQuery(Equals(NODE_ID, str(root.id))))
            else:
                await persist_policy(session, policy.model_copy(update={"id": uuid4(), "root_node_id": uuid4()}))
    audit = ReadOnlyAuditDatabase(database, QueryCounts())
    with pytest.raises(PermissionDenied):
        await create_filesystem_homes(database=audit, resolver=_RESOLVER).get_or_provision(account)
    with pytest.raises(PermissionDenied):
        await create_filesystem_namespaces(database=audit, resolver=_RESOLVER).list(account)


async def test_permanent_removal_retires_homes_across_issuers_and_preserves_other_rights(
    database: Database, account: ManagedFilesystemCaller,
) -> None:
    actor = managed_principal(account.credential.target, account.issuer)
    other = Principal(type=PrincipalType.MANAGED, issuer=actor.issuer, id=f"service:{account.credential.target.target_id}")
    human = Principal(type=PrincipalType.USER, issuer=actor.issuer, id=actor.id)
    homes = create_filesystem_homes(database=database, resolver=_RESOLVER)
    root = await homes.get_or_provision(account)
    foreign = await homes.get_or_provision(replace(account, issuer="foreign"))
    namespace = create_namespace_driver(database=database)
    access = create_access_control_driver(database=database)
    policies = await access.list_namespace_policies()
    metadata = NodeMetadata(content_type={}, attributes={})
    file = await namespace.create_node(root.id, "file", NodeKind.FILE, metadata)
    retained = await namespace.create_node(root.id, "retained", NodeKind.FILE, metadata)
    await access.set_owner(Ownership(node_id=file.id, owner=actor))
    await access.set_owner(Ownership(node_id=retained.id, owner=other))
    for recipient in (human, actor, other):
        await access.add_grant(AccessGrant(
            node_id=file.id, principal=recipient, permissions={Permission.DISCOVER}, recursive=False,
        ))

    credentials = create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    agent_id = account.credential.target.target_id
    assert await credentials.revoke(_ADMIN, agent_id)
    with pytest.raises(PermissionDenied):
        await homes.get_or_provision(account)
    assert await access.list_namespace_policies() == policies
    assert (await access.get_owner(file.id)).owner == actor
    await credentials.delete_revoked(
        _ADMIN, DeleteAgentCredential(agent_id=agent_id, credential_id=account.credential.credential_id),
    )
    retired = {row.root_node_id: row for row in await access.list_namespace_policies()}
    assert retired.keys() == {root.id, foreign.id}
    for previous in policies:
        current = retired[previous.root_node_id]
        owner = (await access.get_owner(previous.root_node_id)).owner
        assert current.id == previous.id and current.revision == previous.revision + 1
        assert current.owners == {owner}
        assert owner == Principal(type=PrincipalType.SYSTEM, issuer=previous.issuer, id=f"retired-home:{previous.root_node_id}")
        assert not current.permissions(current.owners)
        with pytest.raises(ValidationError, match="Invalid personal namespace authority"):
            NamespacePolicy.model_validate({
                **current.model_dump(mode="json"), "owners": [owner.model_copy(update={"id": "retired-home:invalid"})],
            })
    assert (await access.get_owner(file.id)).owner == SYSTEM_ROOT_OWNER
    assert (await access.get_owner(retained.id)).owner == other
    assert {grant.principal for grant in await access.list_grants(file.id)} == {other, human}
    browsing = create_filesystem_browsing(database=database, resolver=_RESOLVER)
    assert (await browsing.get_node(snapshot(human.id, human.issuer, ()), file.id)).id == file.id


async def test_failed_cleanup_rolls_back_and_reused_id_receives_new_home(
    database: Database, account: ManagedFilesystemCaller,
) -> None:
    homes = create_filesystem_homes(database=database, resolver=_RESOLVER)
    root = await homes.get_or_provision(account)
    access = create_access_control_driver(database=database)
    actor = managed_principal(account.credential.target, account.issuer)
    target = account.credential.target
    missing = uuid4()
    await access.set_owner(Ownership(node_id=missing, owner=actor))

    async def remove() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await delete_target_grants_in_session(session, target, registry=account.registry)

    with pytest.raises(MissingNode, match="Incomplete filesystem node batch"):
        await remove()
    assert await homes.get_or_provision(account) == root
    assert (await access.get_owner(root.id)).owner == actor
    await access.clear_node(missing)
    await remove()
    with pytest.raises(PermissionDenied):
        await homes.get_or_provision(account)
    await _enable(database, account)
    assert (await homes.get_or_provision(account)).id != root.id
    with pytest.raises(PermissionDenied):
        await create_filesystem_browsing(database=database, resolver=_RESOLVER).get_node(account, root.id)
