from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from tests.support.connector_permissions import patch_group_permissions
from tests.support.groups import delete_group
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.group_grants import GroupGrantTarget
from umbod.core.group_grants.sources import GrantSources, StaleGrantSources, GrantTargetNotFound
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.group_grants.authorization import InvalidManagedCredential
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry, ManagedCredential
from umbod.core.permissions import authority
from umbod.core.permissions.authority import (
    ConnectorGrantSnapshot,
    ConnectorProjectionUnavailable,
    connector_snapshot_in_session,
)
from umbod.core.agent_tokens.schema import AGENT_CREDENTIAL_TABLE
from umbod.core.groups.stores.schema import GROUP_TABLE
from umbod.core.agent_tokens import (
    AgentCredentialMetadata,
    AgentCredentialStatus,
    AgentCredentialService,
    DeleteAgentCredential,
    PublicMcpAgentIdentity,
    RotateAgentCredential,
)
from umbod.core.agent_tokens.models import StoredAgentCredential
from umbod.core.agent_tokens.store import DatabaseAgentCredentialStore
from umbod.core.credential_expiry import NeverExpires, SystemCredentialClock
from umbod.core.groups.models import GroupInstance, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorPermissionUpdate,
    ConnectorToolRef,
    ConnectorPermissionPatch,
)
from umbod.core.persistence import Database, PersistenceOperationError, ReadSession

from .targets import PROMPT, TOOL, target_for

pytestmark = pytest.mark.asyncio


async def _snapshot(database: Database, identity: PublicMcpAgentIdentity) -> ConnectorGrantSnapshot:
    credential = ManagedCredential(target_for(identity), identity.credential_id, identity.audience)
    async with database.read_session() as session:
        _, snapshot = await connector_snapshot_in_session(session, credential, registry=DEFAULT_TARGET_REGISTRY)
        return snapshot


async def _grant_tool(database: Database, group: GroupInstance) -> None:
    await patch_group_permissions(database, group, ConnectorPermissionPatch(
        (ConnectorPermissionUpdate("another", "enabled"),),
        (CapabilityPermissionUpdate(TOOL, "enabled"),),
    ))


async def test_overlapping_sources_remain_distinct_after_clearing_direct(
    database: Database,
    service: ConnectorGrantManagementService,
    identity: PublicMcpAgentIdentity,
    admin: AdministratorPrincipal,
) -> None:
    for group in (await _snapshot(database, identity)).memberships:
        await _grant_tool(database, group)
    await service.replace(admin, target_for(identity), 0, (TOOL, PROMPT))
    snapshot = await _snapshot(database, identity)
    assert snapshot.capabilities == (PROMPT, TOOL)
    assert len(snapshot.grant_ids(TOOL)) == 3
    assert len(snapshot.grant_ids(PROMPT)) == 1
    assert snapshot.grant_ids(PROMPT).isdisjoint(snapshot.grant_ids(TOOL))
    assert snapshot.tools == (ConnectorToolRef("shared", "read"),)
    assert snapshot.granting_groups(PROMPT) == frozenset()
    await service.replace(admin, target_for(identity), 1, ())
    inherited = await _snapshot(database, identity)
    assert inherited.capabilities == (TOOL,)
    assert len(inherited.grant_ids(TOOL)) == 2
    assert inherited.grant_ids(TOOL) < snapshot.grant_ids(TOOL)
    assert inherited.granting_groups(TOOL) == {"engineering", "support"}


async def test_group_and_member_read_the_same_exact_grant_evidence(
    database: Database,
    service: ConnectorGrantManagementService,
    identity: PublicMcpAgentIdentity,
    admin: AdministratorPrincipal,
) -> None:
    await _grant_tool(database, (await _snapshot(database, identity)).memberships[0])
    agent = await _snapshot(database, identity)
    membership = agent.memberships[0]
    group = await service.read(admin, GroupGrantTarget(kind="group", instance_id=membership.instance_id))
    assert group.memberships == group.inherited == ()
    assert group.direct == agent.capabilities == (TOOL,)
    assert group.granting_groups(TOOL) == {"engineering"}
    assert group.evidence == agent.evidence
    assert group.grant_ids(TOOL) == agent.grant_ids(TOOL)


async def test_one_replaced_membership_blocks_even_direct_grants_and_admin_edits(
    database: Database,
    service: ConnectorGrantManagementService,
    identity: PublicMcpAgentIdentity,
    admin: AdministratorPrincipal,
) -> None:
    await service.replace(admin, target_for(identity), 0, (TOOL,))
    await delete_group(database, "support")
    await create_group_management(database).register_group(RegisterGroup(group_id="support"))
    with pytest.raises(InvalidManagedCredential):
        await _snapshot(database, identity)
    with pytest.raises(StaleGrantSources):
        await service.read(admin, target_for(identity))
    with pytest.raises(StaleGrantSources):
        await service.replace(admin, target_for(identity), 1, ())


async def test_rotation_invalidates_verified_identity(
    credentials: AgentCredentialService,
    database: Database,
    identity: PublicMcpAgentIdentity,
    admin: AdministratorPrincipal,
) -> None:
    await credentials.rotate(
        admin,
        RotateAgentCredential(agent_id=identity.agent_id, expires_at=NeverExpires.NEVER),
    )
    with pytest.raises(InvalidManagedCredential):
        await _snapshot(database, identity)


async def test_revoked_agent_remains_editable_but_removed_agent_is_absent(
    credentials: AgentCredentialService,
    database: Database,
    service: ConnectorGrantManagementService,
    identity: PublicMcpAgentIdentity,
    admin: AdministratorPrincipal,
) -> None:
    await credentials.revoke(admin, identity.agent_id)
    await service.replace(admin, target_for(identity), 0, (TOOL,))
    with pytest.raises(InvalidManagedCredential):
        await _snapshot(database, identity)
    await credentials.delete_revoked(
        admin,
        DeleteAgentCredential(agent_id=identity.agent_id, credential_id=identity.credential_id),
    )
    with pytest.raises(GrantTargetNotFound):
        await service.read(admin, target_for(identity))
    with pytest.raises(GrantTargetNotFound):
        await service.replace(admin, target_for(identity), 1, ())


async def test_elapsed_expiry_denies_runtime_but_not_administration(
    database: Database,
    service: ConnectorGrantManagementService,
    admin: AdministratorPrincipal,
) -> None:
    identity = PublicMcpAgentIdentity(agent_id="a" * 32, credential_id="b" * 32)
    metadata = AgentCredentialMetadata(
        agent_id=identity.agent_id,
        credential_id=identity.credential_id,
        revision=1,
        display_name="Expired",
        memberships=(),
        status=AgentCredentialStatus.ACTIVE,
        expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
    )
    await DatabaseAgentCredentialStore(database, registry=DEFAULT_TARGET_REGISTRY).insert(
        StoredAgentCredential(metadata=metadata, digest="c" * 64, removed=False)
    )
    await service.replace(admin, target_for(identity), 0, (TOOL,))
    with pytest.raises(InvalidManagedCredential):
        await _snapshot(database, identity)


@pytest.mark.parametrize(("invalid", "groups"), [("none", 2), ("rotated", 0), ("stale", 2)])
async def test_one_record_lookup_and_one_pass_over_current_memberships(
    database: Database, identity: PublicMcpAgentIdentity, invalid: str, groups: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if invalid == "stale":
        await delete_group(database, "support")
    issuance = "0" * 32 if invalid == "rotated" else identity.credential_id
    credential = ManagedCredential(target_for(identity), issuance, identity.audience)
    async with database.read_session() as session:
        reads = AsyncMock(wraps=session.find_one)
        monkeypatch.setattr(session, "find_one", reads)
        if invalid == "none":
            context, snapshot = await connector_snapshot_in_session(session, credential, registry=DEFAULT_TARGET_REGISTRY)
            assert snapshot.memberships == context.sources.groups
        else:
            with pytest.raises(InvalidManagedCredential):
                await connector_snapshot_in_session(session, credential, registry=DEFAULT_TARGET_REGISTRY)
        tables = [call.args[0] for call in reads.await_args_list]
        assert tables.count(AGENT_CREDENTIAL_TABLE) == 1
        assert tables.count(GROUP_TABLE) == groups


@pytest.mark.parametrize("unavailable", [False, True], ids=["success", "storage-failure"])
async def test_expiry_during_connector_projection_denies_snapshot(
    database: Database, credentials: AgentCredentialService, admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity, monkeypatch: pytest.MonkeyPatch, unavailable: bool,
) -> None:
    expiry = datetime(2099, 1, 1, tzinfo=timezone.utc)
    rotated = await credentials.rotate(
        admin, RotateAgentCredential(agent_id=identity.agent_id, expires_at=expiry)
    )
    current = await credentials.verify_for_public_mcp(rotated.token)
    clock = Mock(return_value=datetime(2098, 12, 31, tzinfo=timezone.utc))
    monkeypatch.setattr(SystemCredentialClock, "now", clock)
    project = authority.connector_snapshot_for_sources
    failure = PersistenceOperationError("Capability storage unavailable")
    advance = False

    async def projection(
        session: ReadSession, sources: GrantSources, *, registry: GrantTargetRegistry,
    ) -> ConnectorGrantSnapshot:
        snapshot = await project(session, sources, registry=registry)
        if advance:
            clock.return_value = expiry
        if unavailable:
            raise failure
        return snapshot

    monkeypatch.setattr(authority, "connector_snapshot_for_sources", projection)
    if unavailable:
        with pytest.raises(ConnectorProjectionUnavailable) as caught:
            await _snapshot(database, current)
        assert caught.value.__cause__ is failure
    else:
        assert (await _snapshot(database, current)).target == target_for(current)

    advance = True
    with pytest.raises(InvalidManagedCredential):
        await _snapshot(database, current)
    assert clock.return_value == expiry


class InterleavedDatabase:
    def __init__(self, database: Database, change: Callable[[], Awaitable[None]]) -> None:
        self._database = database
        self._change = change
        self.session = database.session
        self.ensure_schema = database.ensure_schema
        self._changed = False

    @asynccontextmanager
    async def read_session(self) -> AsyncIterator[ReadSession]:
        async with self._database.read_session() as session:
            if not self._changed:
                self._changed = True
                await self._change()
            yield session


async def test_one_snapshot_covers_credential_direct_and_inherited_grants(
    database: Database,
    credentials: AgentCredentialService,
    service: ConnectorGrantManagementService,
    identity: PublicMcpAgentIdentity,
    admin: AdministratorPrincipal,
) -> None:
    support = (await _snapshot(database, identity)).memberships[1]

    async def change() -> None:
        await service.replace(admin, target_for(identity), 0, (PROMPT,))
        await _grant_tool(database, support)
        await credentials.revoke(admin, identity.agent_id)

    interleaved = InterleavedDatabase(database, change)
    before = await _snapshot(interleaved, identity)
    assert before.capabilities == ()
    with pytest.raises(InvalidManagedCredential):
        await _snapshot(interleaved, identity)
