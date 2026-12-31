from contextlib import AbstractAsyncContextManager
from dataclasses import replace

import pytest
import pytest_asyncio

from tests.support.filesystem.managed_grants import ACCESS, ADMIN
from tests.umbod.core.filesystem.test_authorized_content import alice, caller, metadata
from tests.umbod.rest.user_catalogue.query_budget_support import CountingDatabase, QueryCounts
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem import AccessGrant, NodeKind, Ownership, Permission
from umbod.core.filesystem.authorization import PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.filesystem.models import managed_principal
from umbod.core.filesystem.sharing import InvalidSharingPolicy, UserSharingRecipient
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry, ManagedCredential
from umbod.core.groups import RegisterGroup
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.persistence import Database, DatabaseSession, TransactionMode
from umbod.infrastructure import create_filesystem_sharing

from .conftest import SharingContext
from .test_additive_policy import command
from .test_managed_policy import grant
from .test_recipient_search import USER, search
from .test_user_policy import observe, user_command


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def delegate(context: SharingContext) -> ManagedFilesystemCaller:
    credentials = create_agent_credential_service(context.database, ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    issued = await credentials.create(
        ADMIN, CreateAgent(display_name="Bot", memberships=(), expires_at=NeverExpires.NEVER),
    )
    verified = await credentials.verify_for_public_mcp(issued.token)
    registry = DEFAULT_TARGET_REGISTRY
    target = registry.target("agent", verified.agent_id)
    credential = ManagedCredential(target, verified.credential_id, verified.audience)
    management = FilesystemGrantManagementService(context.database, ACCESS, "issuer", registry=registry)
    current = await management.read(ADMIN, target)
    await management.replace(
        ADMIN, target, enabled=True, node_shares_enabled=True, direct=(), expected_etag=current.etag,
    )
    await context.policies.add_grant(AccessGrant(
        node_id=context.node.id, principal=managed_principal(target, "issuer"),
        permissions={Permission.DISCOVER, Permission.SHARE}, recursive=True,
    ))
    return ManagedFilesystemCaller(credential, registry, "issuer")


async def test_delegate_searches_and_shares_with_observed_users_by_exact_opaque_id(
    context: SharingContext, delegate: ManagedFilesystemCaller,
) -> None:
    directory = DatabaseIdentityDirectory(context.database)
    local = await observe(directory, "issuer", "private-subject")
    foreign = await observe(directory, "foreign", "private-subject")
    service, node = context.service, context.node.id
    query = search("Display Name", USER)
    result = await service.search_recipients(delegate, node, query)
    assert result == await service.search_recipients(caller(), node, query)
    assert result.recipients == (UserSharingRecipient(type="user", label="Display Name", user_id=local),)
    for identifier in (foreign, "private-subject"):
        with pytest.raises(InvalidSharingPolicy):
            await service.share(delegate, node, user_command(identifier, Permission.READ))
    policy = user_command(local, *Permission)
    saved = await service.share(delegate, node, policy)
    assert saved.changed and saved.recursive and saved.permissions == frozenset(Permission)
    assert not (await service.share(delegate, node, policy)).changed
    summaries = await service.summarize_nodes(delegate, (node,))
    assert summaries == await service.summarize_nodes(caller(), (node,))
    assert summaries.nodes[0].grants[-1].recipient == result.recipients[0]
    assert "private" not in summaries.model_dump_json()


async def test_delegation_rechecks_authority_before_directory_access(
    context: SharingContext, delegate: ManagedFilesystemCaller,
) -> None:
    node = context.node.id
    counts = QueryCounts()
    service = create_filesystem_sharing(
        database=CountingDatabase(context.database, counts), resolver=VerifiedIdentityResolver(), issuer="issuer",
        registry=DEFAULT_TARGET_REGISTRY,
    )
    query = search("Display Name", USER)
    await service.search_recipients(delegate, node, query)
    assert counts.reads["identity_directory_users"] == 1
    counts.reset()
    for actor in (
        replace(delegate, issuer="foreign"),
        replace(delegate, registry=GrantTargetRegistry(delegate.registry.adapters)),
        replace(delegate, credential=replace(delegate.credential, audience="invalid")),
    ):
        with pytest.raises(PermissionDenied):
            await service.search_recipients(actor, node, query)
        with pytest.raises(PermissionDenied):
            await service.share(actor, node, user_command("opaque", Permission.READ))
    for permission in (Permission.SHARE, Permission.DISCOVER):
        await context.policies.add_grant(AccessGrant(
            node_id=node, principal=managed_principal(delegate.credential.target, "issuer"),
            permissions={permission}, recursive=True,
        ))
        with pytest.raises(PermissionDenied):
            await service.search_recipients(delegate, node, query)
        with pytest.raises(PermissionDenied):
            await service.share(delegate, node, user_command("opaque", Permission.READ))
        assert not (await service.summarize_nodes(delegate, (node,))).nodes[0].can_share
    assert counts.reads["identity_directory_users"] == 0
    assert not counts.writes


async def test_delegate_can_expand_managed_and_registered_group_grants(
    context: SharingContext, delegate: ManagedFilesystemCaller,
) -> None:
    await context.groups.register_group(RegisterGroup(group_id="team"))
    service, node = context.service, context.node.id
    group = await service.share(delegate, node, command("team", Permission.DELETE, Permission.SHARE))
    assert group.permissions == {Permission.DELETE, Permission.SHARE} and group.recursive
    managed = await service.share(delegate, node, grant(delegate.credential.target, Permission.DELETE))
    assert managed.permissions == {Permission.DELETE, Permission.SHARE, Permission.DISCOVER}
    assert managed.recursive
    summary = (await service.summarize_nodes(delegate, (node,))).nodes[0]
    assert [entry.permissions for entry in summary.grants] == [group.permissions, managed.permissions]


class SharingDatabase(CountingDatabase):
    def __init__(self, database: Database, counts: QueryCounts) -> None:
        super().__init__(database, counts)
        self.transactions: list[TransactionMode] = []

    def session(self, *, mode: TransactionMode) -> AbstractAsyncContextManager[DatabaseSession]:
        self.transactions.append(mode)
        return super().session(mode=mode)


async def test_search_uses_one_read_session_and_share_rechecks_revoked_authority_inside_writer(
    context: SharingContext, delegate: ManagedFilesystemCaller,
) -> None:
    user_id = await observe(DatabaseIdentityDirectory(context.database), "issuer", "recipient")
    counts = QueryCounts()
    database = SharingDatabase(context.database, counts)
    service = create_filesystem_sharing(database=database, resolver=VerifiedIdentityResolver(), issuer="issuer", registry=DEFAULT_TARGET_REGISTRY)
    node = context.node.id
    for actor in (caller(), delegate):
        counts.reset()
        result = await service.search_recipients(actor, node, search("Display Name", USER))
        assert result.recipients == (UserSharingRecipient(type="user", label="Display Name", user_id=user_id),)
        assert counts.sessions == 1
        assert database.transactions == []

    await context.policies.remove_grant(node, managed_principal(delegate.credential.target, "issuer"))
    counts.reset()
    with pytest.raises(PermissionDenied):
        await service.share(delegate, node, user_command(user_id, Permission.READ))
    assert database.transactions == [TransactionMode.SERIALIZED_WRITE]
    assert counts.sessions == 1
    assert counts.reads["identity_directory_users"] == 0
    assert not counts.writes


async def test_summary_batches_owned_nodes_and_excludes_unowned_nodes(
    context: SharingContext, delegate: ManagedFilesystemCaller,
) -> None:
    counts = QueryCounts()
    database = SharingDatabase(context.database, counts)
    service = create_filesystem_sharing(database=database, resolver=VerifiedIdentityResolver(), issuer="issuer", registry=DEFAULT_TARGET_REGISTRY)
    ids = []
    for index in range(41):
        node = await context.namespace.create_node(context.node.id, str(index), NodeKind.FILE, metadata())
        ids.append(node.id)
        if index:
            await context.policies.set_owner(Ownership(node_id=node.id, owner=alice()))
    one = await service.summarize_nodes(delegate, (ids[1],))
    assert one.nodes[0].can_share
    baseline = counts.reads.copy()
    counts.reset()
    many = await service.summarize_nodes(delegate, (*ids, ids[1]))
    assert [entry.can_share for entry in many.nodes] == [False] + [True] * 40
    assert counts.sessions == 1
    assert counts.reads == baseline
    assert database.transactions == []
