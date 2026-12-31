import pytest

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    AgentCredentialService, CreateAgent, DeleteAgentCredential, IssuedAgentCredential, RotateAgentCredential,
)
from umbod.core.filesystem.sharing.directory import ManagedSharingDirectory
from umbod.core.filesystem.sharing.errors import InvalidSharingPolicy
from umbod.core.group_grants.contracts import DirectoryEntry
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database


@pytest.mark.asyncio
async def test_directory_lists_only_stable_id_and_label_until_permanent_removal(
    database: Database, administrator: AdministratorPrincipal, service: AgentCredentialService,
    issued: IssuedAgentCredential, non_expiring: IssuedAgentCredential,
) -> None:
    registry = DEFAULT_TARGET_REGISTRY
    target = registry.target("agent", issued.metadata.agent_id)
    entry = DirectoryEntry(target, issued.metadata.display_name)
    peer = DirectoryEntry(registry.target("agent", non_expiring.metadata.agent_id), entry.label)
    rotated = await service.rotate(administrator, RotateAgentCredential(agent_id=target.target_id, expires_at=None))
    assert await service.revoke(administrator, target.target_id)
    async with database.read_session() as session:
        directory = ManagedSharingDirectory(session, registry)
        assert set(await directory.search("BuILd", 2)) == {entry, peer}
        assert len(await directory.search("", 1)) == 1
        assert await directory.search(rotated.metadata.credential_id, 10) == ()
        assert await directory.search(target.target_id, 10) == (entry,)
        assert await directory.lookup(frozenset({target})) == (entry,)
        await directory.require(target)

    await service.delete_revoked(administrator, DeleteAgentCredential(
        agent_id=target.target_id, credential_id=rotated.metadata.credential_id,
    ))
    async with database.read_session() as session:
        directory = ManagedSharingDirectory(session, registry)
        assert await directory.search("", 10) == (peer,)
        assert await directory.lookup(frozenset({target})) == ()
        with pytest.raises(InvalidSharingPolicy):
            await directory.require(target)


@pytest.mark.asyncio
async def test_directory_normalizes_admin_names_for_safe_search_and_exact_lookup(
    database: Database, administrator: AdministratorPrincipal, service: AgentCredentialService,
    create_request: CreateAgent,
) -> None:
    issued = await service.create(administrator, CreateAgent(
        display_name="Build\t  Agent\nTeam\u202e", memberships=(), expires_at=create_request.expires_at,
    ))
    target = DEFAULT_TARGET_REGISTRY.target("agent", issued.metadata.agent_id)
    expected = DirectoryEntry(target, "Build Agent Team\ufffd")
    async with database.read_session() as session:
        directory = ManagedSharingDirectory(session, DEFAULT_TARGET_REGISTRY)
        assert await directory.search("BUILD  agent team", 1) == (expected,)
        assert await directory.lookup(frozenset({target})) == (expected,)
        await directory.require(target)
