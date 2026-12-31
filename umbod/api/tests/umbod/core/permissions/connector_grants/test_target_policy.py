from dataclasses import replace
from typing import cast
from uuid import uuid4

import pytest

from tests.support.groups import delete_group
from tests.support.skill_grant_persistence import register_skill_group
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.credential_expiry import NeverExpires
from umbod.core.group_grants.authorization import (
    GrantAuthorizationContext, InvalidManagedCredential,
)
from umbod.core.group_grants.models import GroupGrantTarget
from umbod.core.group_grants.registry import ManagedCredential, TargetPolicy
from umbod.core.group_grants.sources import GrantSources, GrantTargetNotFound, StaleGrantSources
from umbod.core.permissions.authority import connector_snapshot_in_session
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.permissions.ports import AssignablePermissionCatalog
from umbod.core.permissions.stores.reads import read_capability_revision, read_capability_rows
from umbod.core.permissions.stores.schema import CapabilityRecipient
from umbod.core.persistence import Database
from umbod.core.skills.publications import DatabasePublishedSkillReader

from .service_target import ServiceAdapter, service_registry
from .targets import TOOL

pytestmark = pytest.mark.asyncio


async def test_unmanaged_group_cannot_use_managed_replace(
    database: Database, service: ConnectorGrantManagementService, admin: AdministratorPrincipal,
) -> None:
    group = await register_skill_group(database, "team")
    target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
    with pytest.raises(GrantTargetNotFound):
        await service.replace(admin, target, 0, (TOOL,))
    current = await service.read(admin, target)
    assert current.direct == ()
    assert current.revision == 0


async def test_live_target_without_supported_connector_policy_cannot_use_connector_grants(
    database: Database, catalog: AssignablePermissionCatalog, admin: AdministratorPrincipal,
) -> None:
    adapter = ServiceAdapter()
    target = await adapter.create(database, uuid4().hex, ())
    original = ConnectorGrantManagementService(
        database, AdministratorAccess("admins"), catalog, registry=service_registry(adapter)
    )
    saved = await original.replace(admin, target, 0, (TOOL,))
    adapter.policy = TargetPolicy("replacement", frozenset({"skills"}), frozenset())
    service = ConnectorGrantManagementService(
        database, AdministratorAccess("admins"), catalog, registry=service_registry(adapter)
    )
    with pytest.raises(GrantTargetNotFound):
        await service.read(admin, target)
    with pytest.raises(GrantTargetNotFound):
        await service.replace(admin, target, saved.revision, ())
    assert await original.read(admin, target) == saved


async def test_recreated_group_invalidates_third_target_without_blocking_cleanup(
    database: Database, catalog: AssignablePermissionCatalog, admin: AdministratorPrincipal,
) -> None:
    adapter = ServiceAdapter()
    registry = service_registry(adapter)
    group = await register_skill_group(database, "team")
    target = await adapter.create(database, uuid4().hex, (group,))
    service = ConnectorGrantManagementService(
        database, AdministratorAccess("admins"), catalog, registry=registry
    )
    await service.replace(admin, target, 0, (TOOL,))
    await delete_group(database, group.group_id)
    await register_skill_group(database, group.group_id)
    with pytest.raises(StaleGrantSources):
        await service.read(admin, target)
    with pytest.raises(StaleGrantSources):
        await service.replace(admin, target, 1, ())
    recipient = CapabilityRecipient(target_kind=target.kind, target_id=target.target_id)
    async with database.read_session() as session:
        assert len(await read_capability_rows(session, recipient)) == 1
        assert await read_capability_revision(session, recipient) == 1
    await adapter.remove(database, target, registry)
    async with database.read_session() as session:
        assert await read_capability_rows(session, recipient) == ()
        assert await read_capability_revision(session, recipient) == 0


async def test_projection_rejects_an_unassigned_live_group_and_replayed_context(database: Database) -> None:
    adapter = ServiceAdapter()
    registry = service_registry(adapter)
    group = await register_skill_group(database, "unrelated")
    target = await adapter.create(database, uuid4().hex, ())
    credential = ManagedCredential(target, adapter.credential_id, "umbod:mcp")
    forged = GrantSources(target, (group,))
    async with database.read_session() as session:
        context, snapshot = await connector_snapshot_in_session(session, credential, registry=registry)
        assert not snapshot.memberships
        for invalid in (
            context,
            forged,
            GrantAuthorizationContext(credential, forged, NeverExpires.NEVER),
            replace(context, sources=forged),
            replace(credential, credential_id=uuid4().hex),
        ):
            with pytest.raises(InvalidManagedCredential):
                await connector_snapshot_in_session(session, cast(ManagedCredential, invalid), registry=registry)
        with pytest.raises(InvalidManagedCredential):
            await connector_snapshot_in_session(session, credential, registry=service_registry(ServiceAdapter()))
    async with database.read_session() as session:
        with pytest.raises(InvalidManagedCredential):
            await connector_snapshot_in_session(session, cast(ManagedCredential, context), registry=registry)


@pytest.mark.parametrize("duplicate", [True, False], ids=["duplicate", "recreated"])
async def test_invalid_memberships_deny_both_projections(database: Database, duplicate: bool) -> None:
    adapter = ServiceAdapter()
    registry = service_registry(adapter)
    group = await register_skill_group(database, "team")
    target = await adapter.create(database, uuid4().hex, (group, group) if duplicate else (group,))
    if not duplicate:
        await delete_group(database, group.group_id)
        await register_skill_group(database, group.group_id)
    credential = ManagedCredential(target, adapter.credential_id, "umbod:mcp")
    async with database.read_session() as session:
        with pytest.raises(InvalidManagedCredential):
            await connector_snapshot_in_session(session, credential, registry=registry)
    with pytest.raises(InvalidManagedCredential):
        await DatabasePublishedSkillReader(database, registry=registry).list_for_credential(credential)
