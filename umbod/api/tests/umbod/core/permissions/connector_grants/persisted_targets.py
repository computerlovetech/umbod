import asyncio
from dataclasses import dataclass
from typing import Literal

import pytest

from tests.support.filesystem.managed_grants import (
    ACCESS as _ACCESS, ADMIN as _ADMIN, ISSUER, issue_target, shared_namespace,
)
from tests.support.connector_permissions import register_group_with_grants
from tests.support.groups import delete_group
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.filesystem.namespaces import NamespaceAccessChange
from umbod.core.filesystem.target_grants import (
    FilesystemGrantManagementService, FilesystemGrantSnapshot, NamespaceAssignment,
)
from umbod.core.group_grants.authorization import InvalidManagedCredential, authorize_in_session
from umbod.core.group_grants.gates import DomainOptInResource, domain_enabled
from umbod.core.group_grants.models import Grant, GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry, ManagedCredential
from umbod.core.group_grants.sources import GrantTargetNotFound, StaleGrantSources, resolve_grant_sources
from umbod.core.group_grants.store import DatabaseGrantReader
from umbod.core.groups.models import GroupInstance
from umbod.core.permissions.authority import (
    ConnectorGrantSnapshot,
    connector_snapshot_in_session,
    read_connector_grants_in_session,
)
from umbod.core.permissions.management import ConnectorGrantManagementService, GrantRevisionConflict
from umbod.core.permissions.ports import AssignablePermissionCatalog
from umbod.core.permissions.stores.reads import read_capability_revision, read_capability_rows
from umbod.core.permissions.stores.schema import CapabilityRecipient
from umbod.core.persistence import Database, TransactionMode
from umbod.core.skills.grant_reader import read_skill_refs
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillRef
from umbod.core.skills.publications import DatabasePublishedSkillReader
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.target_grants import SkillGrantManagementService, SkillGrantSnapshot
from umbod.core.system_settings.target_exposure import (
    NO_TARGET_EXPOSURE, TargetExposure, read_target_exposure, replace_target_exposure_in_session,
)

from .service_target import NonLoginAdapter, RoutableService, ServiceAdapter
from .targets import PROMPT, TOOL, permission_catalog, shared_catalog

_EXPOSURE = TargetExposure(True, {"connector:shared": "deferred"})


@dataclass(frozen=True)
class Assignments:
    connectors: ConnectorGrantSnapshot
    skills: SkillGrantSnapshot


@dataclass(frozen=True)
class PersistedTargets:
    adapter: ServiceAdapter
    registry: GrantTargetRegistry
    service: Assignments
    agent: Assignments
    recipient: NonLoginAdapter
    recipient_skills: SkillGrantSnapshot
    recipient_files: FilesystemGrantSnapshot
    agent_files: FilesystemGrantSnapshot
    groups: tuple[GroupInstance, ...]
    skill: SkillRef


async def _assign(
    database: Database, catalog: AssignablePermissionCatalog, registry: GrantTargetRegistry,
    target: GrantTarget, skill: SkillRef,
) -> Assignments:
    connectors = ConnectorGrantManagementService(database, _ACCESS, catalog, registry=registry)
    skills = SkillGrantManagementService(database, _ACCESS, registry=registry)
    initial = await skills.read(_ADMIN, target)
    assert not initial.enabled and initial.requires_opt_in
    assert not initial.effective
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await replace_target_exposure_in_session(
            session, target, enabled=True, overrides=_EXPOSURE.overrides, registry=registry,
        )
    return Assignments(
        await connectors.replace(_ADMIN, target, 0, (TOOL,)),
        await skills.replace(_ADMIN, target, initial.etag, True, (skill,)),
    )


async def prepare_targets(database: Database) -> PersistedTargets:
    catalog = await shared_catalog(database)
    agent = await issue_target(database)
    identifier = agent.target_id
    source = await configure_skill_source(database)
    await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "a" * 40, "triage")
    skill = SkillRef(source_id=source.id, name="triage")
    groups = (
        await register_group_with_grants(database, "support", (), (TOOL,)),
        await register_group_with_grants(database, identifier, (), (TOOL,)),
    )
    for group in groups:
        assert await DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY).grant(group, skill) is True
    adapter = RoutableService()
    recipient = NonLoginAdapter()
    registry = GrantTargetRegistry((
        *DEFAULT_TARGET_REGISTRY.adapters, adapter.registration(), recipient.registration(),
    ))
    target = await adapter.create(database, identifier, groups)
    non_login = await recipient.create(database, identifier, groups)
    namespace = await shared_namespace(database, "Shared", *(
        NamespaceAccessChange(**group.model_dump(), access="read") for group in groups
    ))
    files = FilesystemGrantManagementService(database, _ACCESS, ISSUER, registry=registry)
    skills = SkillGrantManagementService(database, _ACCESS, registry=registry)
    direct = (NamespaceAssignment(namespace_id=namespace.id, access="read_write"),)
    return PersistedTargets(
        adapter,
        registry,
        await _assign(database, catalog, registry, target, skill),
        await _assign(database, catalog, registry, agent, skill),
        recipient,
        await skills.replace(_ADMIN, non_login, (await skills.read(_ADMIN, non_login)).etag, True, (skill,)),
        await files.replace(
            _ADMIN, non_login, expected_etag=(await files.read(_ADMIN, non_login)).etag,
            enabled=True, node_shares_enabled=False, direct=direct,
        ),
        await files.replace(
            _ADMIN, agent, expected_etag=(await files.read(_ADMIN, agent)).etag,
            enabled=True, node_shares_enabled=False, direct=direct,
        ),
        groups,
        skill,
    )


async def verify_reloaded_grants(database: Database, state: PersistedTargets) -> None:
    registry = state.registry
    target = state.service.connectors.target
    catalog = await permission_catalog(database)
    connectors = ConnectorGrantManagementService(database, _ACCESS, catalog, registry=registry)
    skills = SkillGrantManagementService(database, _ACCESS, registry=registry)
    saved = await connectors.read(_ADMIN, target)
    assert saved == state.service.connectors
    assert saved.direct == saved.capabilities == (TOOL,)
    assert saved.revision == 1
    assert saved.memberships == state.groups
    assert tuple(item.capabilities for item in saved.inherited) == ((TOOL,), (TOOL,))
    assert saved.granting_groups(TOOL) == {group.group_id for group in state.groups}
    assert len(saved.grant_ids(TOOL)) == 3
    assert saved.grant_ids(TOOL).isdisjoint(state.agent.connectors.grant_ids(TOOL))
    view = await skills.read(_ADMIN, target)
    assert view == state.service.skills
    assert view.enabled and view.direct == view.effective == (state.skill,)
    assert [(item.group_id, item.instance_id, item.skills) for item in view.inherited] == [
        (group.group_id, group.instance_id, (state.skill,)) for group in state.groups
    ]
    async with database.read_session() as session:
        credential = ManagedCredential(target, state.adapter.credential_id, "umbod:mcp")
        context, projected = await connector_snapshot_in_session(session, credential, registry=registry)
        assert projected == saved
        sources = context.sources
        assert {item.source for item in saved.evidence} == set(sources.all_targets)
        for group_target in sources.inherited_targets:
            group_view = await read_connector_grants_in_session(session, group_target, registry=registry)
            assert group_view.evidence == tuple(item for item in saved.evidence if item.source == group_target)
        assert await domain_enabled(session, target, "skills", registry=registry)
        with pytest.raises(InvalidManagedCredential):
            await connector_snapshot_in_session(session, credential, registry=DEFAULT_TARGET_REGISTRY)
    reader = DatabasePublishedSkillReader(database, registry=registry)
    published = await reader.list_for_credential(credential)
    assert [(item.source_id, item.skill.name) for item in published] == [(state.skill.source_id, state.skill.name)]
    with pytest.raises(InvalidManagedCredential):
        await DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY).list_for_credential(credential)
    await _verify_isolation(database, catalog, state.service)
    await _verify_non_login(database, state)


async def _verify_non_login(database: Database, state: PersistedTargets) -> None:
    target = state.recipient_files.target
    registry = state.registry
    files = FilesystemGrantManagementService(database, _ACCESS, ISSUER, registry=registry)
    skills = SkillGrantManagementService(database, _ACCESS, registry=registry)
    snapshot = await files.read(_ADMIN, target)
    assert snapshot == state.recipient_files
    assert snapshot.enabled and not snapshot.requires_opt_in
    row, = snapshot.namespaces
    assert row.direct == row.effective == "read_write"
    assert {(item.group_id, item.instance_id, item.access) for item in row.inherited} == {
        (group.group_id, group.instance_id, "read") for group in state.groups
    }
    saved = await skills.read(_ADMIN, target)
    assert saved == state.recipient_skills
    assert saved.direct == saved.effective == (state.skill,)
    assert saved.inherited == state.service.skills.inherited
    async with database.read_session() as session:
        markers = DatabaseGrantReader(
            session, "domain_opt_in", Grant[DomainOptInResource, Literal["enable"]], registry=registry,
        )
        assert [grant.resource.domain for grant in await markers.list_for_target(target)] == ["skills"]
        forged = ManagedCredential(target, state.adapter.credential_id, "umbod:mcp")
        with pytest.raises(InvalidManagedCredential):
            await authorize_in_session(session, forged, registry=registry)


async def _verify_isolation(
    database: Database, catalog: AssignablePermissionCatalog, service: Assignments,
) -> None:
    target = service.connectors.target
    isolated = ConnectorGrantManagementService(database, _ACCESS, catalog, registry=DEFAULT_TARGET_REGISTRY)
    isolated_skills = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    with pytest.raises(GrantTargetNotFound):
        await isolated.read(_ADMIN, target)
    with pytest.raises(GrantTargetNotFound):
        await isolated.replace(_ADMIN, target, service.connectors.revision, (PROMPT,))
    with pytest.raises(GrantTargetNotFound):
        await isolated_skills.read(_ADMIN, target)
    with pytest.raises(GrantTargetNotFound):
        await isolated_skills.replace(_ADMIN, target, service.skills.etag, False, ())


async def _abort_removal(database: Database, state: PersistedTargets) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await state.adapter.remove_in_session(session, state.service.connectors.target, state.registry)
        await state.recipient.remove_in_session(session, state.recipient_files.target, state.registry)
        raise RuntimeError("abort removal")


async def _compete_for_revision(database: Database, state: PersistedTargets) -> None:
    service = ConnectorGrantManagementService(
        database, _ACCESS, await permission_catalog(database), registry=state.registry,
    )
    saved = state.service.connectors
    results = await asyncio.gather(*(
        service.replace(_ADMIN, saved.target, saved.revision, direct)
        for direct in ((PROMPT,), (TOOL, PROMPT))
    ), return_exceptions=True)
    assert sum(isinstance(item, GrantRevisionConflict) for item in results) == 1
    winner, = (item for item in results if isinstance(item, ConnectorGrantSnapshot))
    assert winner.revision == saved.revision + 1
    assert winner == await service.read(_ADMIN, saved.target)


async def _remove_stale_recipient(database: Database, state: PersistedTargets) -> None:
    target = state.recipient_files.target
    retired = await register_skill_group(database, "retired")
    await state.recipient.set_memberships(database, target, (*state.groups, retired))
    await delete_group(database, retired.group_id)
    replacement = await register_skill_group(database, retired.group_id)
    assert replacement.instance_id != retired.instance_id
    async with database.read_session() as session:
        with pytest.raises(StaleGrantSources):
            await resolve_grant_sources(session, target, registry=state.registry)
    await state.recipient.remove(database, target, state.registry)


async def verify_removal(database: Database, state: PersistedTargets) -> None:
    registry = state.registry
    target = state.service.connectors.target
    non_login = state.recipient_files.target
    with pytest.raises(RuntimeError, match="abort removal"):
        await _abort_removal(database, state)
    async with database.read_session() as session:
        assert await read_target_exposure(session, target, registry=registry) == _EXPOSURE
        assert await read_connector_grants_in_session(session, target, registry=registry) == state.service.connectors
    skills = SkillGrantManagementService(database, _ACCESS, registry=registry)
    assert await skills.read(_ADMIN, target) == state.service.skills
    await _compete_for_revision(database, state)
    await state.adapter.remove(database, target, registry)
    await _verify_non_login(database, state)
    await _remove_stale_recipient(database, state)
    recipient = CapabilityRecipient(target_kind=target.kind, target_id=target.target_id)
    async with database.read_session() as session:
        with pytest.raises(GrantTargetNotFound):
            await resolve_grant_sources(session, target, registry=registry)
        with pytest.raises(GrantTargetNotFound):
            await resolve_grant_sources(session, non_login, registry=registry)
        assert await read_target_exposure(session, target, registry=registry) == NO_TARGET_EXPOSURE
        assert await read_target_exposure(session, state.agent.connectors.target, registry=registry) == _EXPOSURE
        assert await read_capability_rows(session, recipient) == ()
        assert await read_capability_revision(session, recipient) == 0
        assert not await domain_enabled(session, target, "skills", registry=registry)
        assert not await read_skill_refs(session, target, registry=registry)
        agent = state.agent.connectors.target
        assert await read_connector_grants_in_session(session, agent, registry=registry) == state.agent.connectors
        for group in state.groups:
            current = await read_connector_grants_in_session(session, registry.target("group", group.instance_id), registry=registry)
            assert current.revision == 1
            assert current.grant_ids(TOOL) < state.service.connectors.grant_ids(TOOL)
            assert await read_skill_refs(session, current.target, registry=registry) == (state.skill,)
    assert await skills.read(_ADMIN, agent) == state.agent.skills
    files = FilesystemGrantManagementService(database, _ACCESS, ISSUER, registry=registry)
    assert await files.read(_ADMIN, agent) == state.agent_files
    recreated = await state.recipient.create(database, non_login.target_id, ())
    empty = await skills.read(_ADMIN, recreated)
    assert not empty.enabled and not empty.direct
    fresh = await files.read(_ADMIN, recreated)
    assert fresh.enabled and fresh.namespaces[0].direct == fresh.namespaces[0].effective == "none"
