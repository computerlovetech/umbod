import pytest
from pydantic import ValidationError

from tests.support.groups import delete_group
from umbod.core.administrator.access import AdministratorAccessDenied
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    AgentCredentialConflict,
    AgentCredentialService,
    AgentCredentialStatus,
    AgentGroupNotFound,
    AgentNotFound,
    CreateAgent,
    DeleteAgentCredential,
    InvalidAgentCredential,
    IssuedAgentCredential,
    RotateAgentCredential,
    UpdateAgent,
)
from umbod.core.groups import GroupInstance, GroupManagementService, RegisterGroup
from umbod.core.groups.stores.composition import create_group_catalogue
from umbod.core.persistence import Database

pytestmark = pytest.mark.asyncio


async def test_zero_memberships_require_no_group_and_same_names_do_not_share_identity(
    service: AgentCredentialService, administrator: AdministratorPrincipal, database: Database,
) -> None:
    await delete_group(database, "agent-group")
    assert await create_group_catalogue(database).list_catalogue() == ()
    request = CreateAgent(display_name=" Build ", memberships=(), expires_at=None)
    first = await service.create(administrator, request)
    other = await service.create(administrator, request)
    assert first.metadata.display_name == other.metadata.display_name == "Build"
    assert first.metadata.memberships == ()
    assert first.metadata.revision == 1
    assert first.metadata.agent_id != other.metadata.agent_id
    assert (await service.verify_for_public_mcp(first.token)).credential_id == first.metadata.credential_id


async def test_one_stale_membership_blocks_credential_until_explicit_repair(
    service: AgentCredentialService, administrator: AdministratorPrincipal,
    database: Database, group_management: GroupManagementService, issued: IssuedAgentCredential,
) -> None:
    original = issued.metadata
    identity = await service.verify_for_public_mcp(issued.token)
    await group_management.register_group(RegisterGroup(group_id="second"))
    options = await create_group_catalogue(database).list_catalogue()
    assert [group.label for group in options] == ["Agent group", "second"]
    groups = tuple(GroupInstance(group_id=o.group_id, instance_id=o.instance_id) for o in options)
    edit = UpdateAgent(
        agent_id=original.agent_id, display_name=" Edited ", memberships=groups[::-1], expected_revision=1,
    )
    changed = await service.update(administrator, edit)
    assert changed == original.model_copy(update={
        "display_name": "Edited", "memberships": groups, "revision": 2,
    })
    assert await service.verify_for_public_mcp(issued.token) == identity
    await delete_group(database, "second")
    await group_management.register_group(RegisterGroup(group_id="second"))
    with pytest.raises(InvalidAgentCredential):
        await service.verify_for_public_mcp(issued.token)
    with pytest.raises(AgentGroupNotFound):
        await service.rotate(administrator, RotateAgentCredential(agent_id=original.agent_id, expires_at=None))
    with pytest.raises(AgentGroupNotFound):
        await service.update(administrator, edit.model_copy(update={"display_name": "Invalid", "expected_revision": 2}))
    assert await service.list_agents(administrator) == (changed,)
    repaired = await service.update(administrator, edit.model_copy(update={"memberships": (), "expected_revision": 2}))
    assert repaired.memberships == ()
    assert await service.verify_for_public_mcp(issued.token) == identity


async def test_edits_do_not_reactivate_revoked_or_removed_credentials(
    service: AgentCredentialService, administrator: AdministratorPrincipal,
    issued: IssuedAgentCredential, database: Database,
) -> None:
    agent_id = issued.metadata.agent_id
    edit = UpdateAgent(agent_id=agent_id, display_name="Rename", memberships=(), expected_revision=1)
    await delete_group(database, "agent-group")
    assert await service.revoke(administrator, agent_id)
    with pytest.raises(AgentCredentialConflict):
        await service.update(administrator, edit)
    with pytest.raises(AgentGroupNotFound):
        await service.update(administrator, edit.model_copy(update={
            "memberships": issued.metadata.memberships, "expected_revision": 2,
        }))
    changed = await service.update(administrator, edit.model_copy(update={"expected_revision": 2}))
    assert changed.status is AgentCredentialStatus.REVOKED
    with pytest.raises(InvalidAgentCredential):
        await service.verify_for_public_mcp(issued.token)
    await service.delete_revoked(administrator, DeleteAgentCredential(
        agent_id=agent_id, credential_id=issued.metadata.credential_id,
    ))
    with pytest.raises(AgentNotFound):
        await service.update(administrator, edit.model_copy(update={"expected_revision": 4}))
    assert await service.list_agents(administrator) == ()


async def test_edit_and_agent_listing_require_admin(
    service: AgentCredentialService, issued: IssuedAgentCredential,
) -> None:
    principal = AdministratorPrincipal(memberships=("agent-group",))
    with pytest.raises(AdministratorAccessDenied):
        await service.list_agents(principal)
    with pytest.raises(AdministratorAccessDenied):
        await service.update(principal, UpdateAgent(
            agent_id=issued.metadata.agent_id, display_name="Name", memberships=(), expected_revision=1,
        ))


async def test_duplicate_group_ids_rejected_even_for_distinct_instances(create_request: CreateAgent) -> None:
    group = create_request.memberships[0]
    with pytest.raises(ValidationError, match="Duplicate group ID"):
        CreateAgent(
            display_name="Build", expires_at=None,
            memberships=(group, GroupInstance(group_id=group.group_id, instance_id="a" * 32)),
        )
