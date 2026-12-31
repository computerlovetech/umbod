import asyncio
from collections.abc import Awaitable, Callable

import pytest

from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from umbod.core.activation.domain import ActivationStatus, CapabilityRef
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.administrator.access import AdministratorAccess, AdministratorAccessDenied
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import AgentCredentialService, DeleteAgentCredential, PublicMcpAgentIdentity, UpdateAgent
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.group_grants.sources import GrantTargetNotFound
from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, SaveConnectorDefinition
from umbod.core.permissions.authority import ConnectorGrantSnapshot
from umbod.core.permissions.domain import AssignablePermissionTargets, ConnectorCapabilityRef
from umbod.core.permissions.management import (
    ConnectorGrantManagementService,
    GrantRevisionConflict,
    InvalidGrant,
)
from umbod.core.permissions.ports import AssignablePermissionCatalog
from umbod.core.permissions.stores.reads import read_capability_revision, read_capability_rows
from umbod.core.permissions.stores.schema import CapabilityRecipient
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store

from .targets import PROMPT, SHARED, TOOL, target_for

pytestmark = pytest.mark.asyncio


async def test_only_one_concurrent_replacement_commits(
    service: ConnectorGrantManagementService,
    admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity,
) -> None:
    target = target_for(identity)
    outcomes = await asyncio.gather(
        *(service.replace(admin, target, 0, (ref,)) for ref in (TOOL, PROMPT)),
        return_exceptions=True,
    )
    assert sum(isinstance(item, GrantRevisionConflict) for item in outcomes) == 1
    (winner,) = (item for item in outcomes if isinstance(item, ConnectorGrantSnapshot))
    assert winner.revision == 1
    assert winner == await service.read(admin, target)


async def test_orphans_may_remain_but_cannot_be_readded_after_clearing(
    database: Database,
    service: ConnectorGrantManagementService,
    admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity,
) -> None:
    target = target_for(identity)
    initial = await service.replace(admin, target, 0, (TOOL,))
    activation = await create_capability_activation_store(database)
    await activation.set_status(CapabilityRef("downstream_mcp", "shared", "tool", "read"), ActivationStatus.DISABLED)
    retained = await service.replace(admin, target, 1, (TOOL, PROMPT))
    assert retained.direct == (PROMPT, TOOL)
    assert retained.grant_ids(TOOL) == initial.grant_ids(TOOL)
    await service.replace(admin, target, 2, ())
    with pytest.raises(InvalidGrant):
        await service.replace(admin, target, 3, (TOOL,))
    cleared = await service.read(admin, target)
    assert cleared.revision == 3
    assert cleared.direct == ()


async def test_noop_advances_revision_but_only_regrant_changes_evidence(
    service: ConnectorGrantManagementService,
    admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity,
) -> None:
    target = target_for(identity)
    initial = await service.replace(admin, target, 0, (TOOL,))
    retained = await service.replace(admin, target, 1, (TOOL,))
    assert retained.revision == 2
    assert retained.evidence == initial.evidence
    await service.replace(admin, target, 2, ())
    restored = await service.replace(admin, target, 3, (TOOL,))
    assert restored.grant_ids(TOOL).isdisjoint(initial.grant_ids(TOOL))


@pytest.mark.parametrize(
    "invalid",
    [
        ConnectorCapabilityRef("personal", "tool", "read"),
        ConnectorCapabilityRef("shared", "tool", "*"),
        ConnectorCapabilityRef("shared", "tool", "missing"),
        ConnectorCapabilityRef("shared", "resource", "read"),
        ConnectorCapabilityRef("shared", "tool", " "),
        TOOL,
    ],
    ids=["excluded-connector", "wildcard", "unknown", "wrong-kind", "blank", "duplicate"],
)
async def test_invalid_addition_rejects_entire_replacement(
    service: ConnectorGrantManagementService,
    admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity,
    invalid: ConnectorCapabilityRef,
) -> None:
    target = target_for(identity)
    previous = await service.replace(admin, target, 0, (PROMPT,))
    with pytest.raises(InvalidGrant):
        await service.replace(admin, target, 1, (TOOL, invalid))
    assert await service.read(admin, target) == previous


async def test_personal_connector_is_rejected_even_when_listed(
    database: Database,
    service: ConnectorGrantManagementService,
    admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity,
    catalog: AssignablePermissionCatalog,
) -> None:
    stores = await create_downstream_mcp_stores_for_test("permissions-test-secret", database)
    await stores.definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
        connector_id="shared", display_name="Shared", endpoint_url=SHARED.endpoint_url,
        authorization_mode="personal",
    )))
    assert (await catalog.list_assignable_targets()).tools
    with pytest.raises(InvalidGrant):
        await service.replace(admin, target_for(identity), 0, (TOOL,))


class InterleavedCatalog:
    def __init__(self, catalog: AssignablePermissionCatalog, change: Callable[[], Awaitable[None]]) -> None:
        self.has_capability = catalog.has_capability
        self.has_connector = catalog.has_connector
        self._catalog = catalog
        self._change = change

    async def list_assignable_targets(self) -> AssignablePermissionTargets:
        targets = await self._catalog.list_assignable_targets()
        await self._change()
        return targets


async def test_removal_during_validation_cannot_resurrect_direct_grants(
    database: Database, admin: AdministratorPrincipal, identity: PublicMcpAgentIdentity,
    credentials: AgentCredentialService, catalog: AssignablePermissionCatalog,
) -> None:
    async def remove() -> None:
        await credentials.delete_revoked(admin, DeleteAgentCredential(
            agent_id=identity.agent_id, credential_id=identity.credential_id,
        ))

    access = AdministratorAccess("admins")
    target = target_for(identity)
    await ConnectorGrantManagementService(database, access, catalog, registry=DEFAULT_TARGET_REGISTRY).replace(admin, target, 0, (PROMPT,))
    assert await credentials.revoke(admin, identity.agent_id)
    racing = ConnectorGrantManagementService(database, access, InterleavedCatalog(catalog, remove), registry=DEFAULT_TARGET_REGISTRY)
    with pytest.raises(GrantTargetNotFound):
        await racing.replace(admin, target, 1, (TOOL,))
    assert await credentials.list_agents(admin) == ()
    recipient = CapabilityRecipient(target_kind="agent", target_id=identity.agent_id)
    async with database.read_session() as session:
        assert await read_capability_rows(session, recipient) == ()
        assert await read_capability_revision(session, recipient) == 0


@pytest.mark.parametrize("change_kind", ["generation", "publication", "activation"])
async def test_changed_eligibility_rolls_back_removal_and_addition(
    database: Database,
    service: ConnectorGrantManagementService,
    admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity,
    catalog: AssignablePermissionCatalog,
    change_kind: str,
) -> None:
    async def change() -> None:
        if change_kind == "generation":
            stores = await create_downstream_mcp_stores_for_test("permissions-test-secret", database)
            await stores.definitions.save(SaveConnectorDefinition(definition=SHARED))
        elif change_kind == "publication":
            publication = await create_connector_publishing_store(database)
            await publication.unpublish_connector("shared")
        else:
            activation = await create_capability_activation_store(database)
            await activation.set_status(CapabilityRef("downstream_mcp", "shared", "tool", "read"), ActivationStatus.DISABLED)

    target = target_for(identity)
    previous = await service.replace(admin, target, 0, (PROMPT,))
    racing = ConnectorGrantManagementService(database, AdministratorAccess("admins"), InterleavedCatalog(catalog, change), registry=DEFAULT_TARGET_REGISTRY)
    with pytest.raises(InvalidGrant):
        await racing.replace(admin, target, 1, (TOOL,))
    assert await service.read(admin, target) == previous


async def test_stale_catalogue_cannot_grant_a_missing_capability(
    database: Database,
    admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity,
    catalog: AssignablePermissionCatalog,
) -> None:
    targets = await catalog.list_assignable_targets()

    class StaleCatalog:
        async def list_assignable_targets(self) -> AssignablePermissionTargets:
            return targets

        async def has_connector(self, connector_id: str) -> bool:
            return connector_id == "shared"

        async def has_capability(self, capability: ConnectorCapabilityRef) -> bool:
            return capability == TOOL

    stores = await create_downstream_mcp_stores_for_test("permissions-test-secret", database)
    await stores.catalogs.delete(ConnectorIdQuery(connector_id="shared"))
    service = ConnectorGrantManagementService(database, AdministratorAccess("admins"), StaleCatalog(), registry=DEFAULT_TARGET_REGISTRY)
    with pytest.raises(InvalidGrant):
        await service.replace(admin, target_for(identity), 0, (TOOL,))


async def test_grants_and_memberships_have_independent_revisions(
    service: ConnectorGrantManagementService,
    admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity,
    credentials: AgentCredentialService,
) -> None:
    target = target_for(identity)
    await service.replace(admin, target, 0, (TOOL,))
    await credentials.update(
        admin,
        UpdateAgent(
            agent_id=identity.agent_id, display_name="Renamed", memberships=(), expected_revision=1
        ),
    )
    current = await service.read(admin, target)
    assert current.memberships == ()
    assert current.direct == (TOOL,)
    assert current.revision == 1


async def test_non_administrator_cannot_read_or_replace(
    service: ConnectorGrantManagementService, identity: PublicMcpAgentIdentity
) -> None:
    member = AdministratorPrincipal(memberships=("support",))
    with pytest.raises(AdministratorAccessDenied):
        await service.read(member, target_for(identity))
    with pytest.raises(AdministratorAccessDenied):
        await service.replace(member, target_for(identity), 0, (TOOL,))
