from uuid import uuid4

import pytest

from tests.support.explicit_group_grants import (
    ArtifactGrant,
    ArtifactResource,
    artifact_reader,
    artifact_store,
    register_group_instance,
)
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    AgentCredentialService,
    DeleteAgentCredential,
    IssuedAgentCredential,
    RotateAgentCredential,
)
from umbod.core.filesystem.models import AccessGrant, Permission, managed_principal
from umbod.infrastructure import create_access_control_driver
from umbod.core.group_grants.gates import domain_enabled, set_domain_enabled
from umbod.core.group_grants.models import AgentGrantTarget, GrantAddition
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorCapabilityRef
from umbod.core.permissions.stores.capability_grants import apply_capability_updates
from umbod.core.permissions.stores.reads import read_capability_revision, read_capability_rows
from umbod.core.permissions.stores.schema import CapabilityRecipient
from umbod.core.persistence import Database, TransactionMode
from umbod.core.system_settings.target_exposure import (
    NO_TARGET_EXPOSURE,
    read_target_exposure,
    replace_target_exposure_in_session,
)


@pytest.mark.asyncio
async def test_removal_clears_only_the_agent_grants_and_revision(
    database: Database, administrator: AdministratorPrincipal,
    service: AgentCredentialService, issued: IssuedAgentCredential,
) -> None:
    agent_id = issued.metadata.agent_id
    target = AgentGrantTarget(kind="agent", agent_id=agent_id)
    agent = CapabilityRecipient(target_kind="agent", target_id=agent_id)
    await register_group_instance(database, agent_id)
    group = CapabilityRecipient(target_kind="group", target_id=agent_id)
    assignment = CapabilityPermissionUpdate(ConnectorCapabilityRef("shared", "tool", "read"), "enabled")
    explicit = ArtifactGrant(
        target=target, resource=ArtifactResource(kind="artifact", collection="books", name="one"), action="read",
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await set_domain_enabled(session, target, "skills", True, registry=DEFAULT_TARGET_REGISTRY)
        assert await read_target_exposure(session, target, registry=DEFAULT_TARGET_REGISTRY) == NO_TARGET_EXPOSURE
        await replace_target_exposure_in_session(
            session, target, enabled=True, overrides={"connector:shared": "deferred"},
            registry=DEFAULT_TARGET_REGISTRY,
        )
        assert await artifact_store(session).add(explicit) is GrantAddition.STORED
        for recipient in (group, agent):
            await apply_capability_updates(session, recipient, (assignment,))
        agent_rows = await read_capability_rows(session, agent)
        group_rows = await read_capability_rows(session, group)
        assert agent_rows[0].grant_id != group_rows[0].grant_id

    access = create_access_control_driver(database=database)
    grant = AccessGrant(
        node_id=uuid4(), principal=managed_principal(target, "issuer"), permissions={Permission.READ}, recursive=False,
    )
    await access.add_grant(grant)
    rotated = await service.rotate(administrator, RotateAgentCredential(agent_id=agent_id, expires_at=None))
    assert await service.revoke(administrator, agent_id)
    assert await access.list_grants(grant.node_id) == [grant]
    async with database.read_session() as session:
        assert await domain_enabled(session, target, "skills", registry=DEFAULT_TARGET_REGISTRY)
        exposure = await read_target_exposure(session, target, registry=DEFAULT_TARGET_REGISTRY)
        assert exposure.active("connector:shared") == "deferred"
        assert await artifact_reader(session).list_for_target(target) == (explicit,)
        assert await read_capability_rows(session, agent) == agent_rows
        assert await read_capability_revision(session, agent) == 1

    await service.delete_revoked(administrator, DeleteAgentCredential(
        agent_id=agent_id, credential_id=rotated.metadata.credential_id,
    ))
    assert await access.list_grants(grant.node_id) == []
    async with database.read_session() as session:
        assert not await domain_enabled(session, target, "skills", registry=DEFAULT_TARGET_REGISTRY)
        assert await read_target_exposure(session, target, registry=DEFAULT_TARGET_REGISTRY) == NO_TARGET_EXPOSURE
        assert await artifact_reader(session).list_for_target(target) == ()
        assert await read_capability_rows(session, agent) == ()
        assert await read_capability_revision(session, agent) == 0
        assert await read_capability_rows(session, group) == group_rows
        assert await read_capability_revision(session, group) == 1
