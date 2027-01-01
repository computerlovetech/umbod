from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from tests.support.groups import delete_group
from tests.support.skill_grant_persistence import (
    preview_skills,
    publish_skills,
    register_skill_group,
)
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.administrator.access import (
    AdministratorAccess,
    AdministratorAccessDenied,
)
from umbod.core.administrator.connector_configuration.models import (
    AdministratorPrincipal,
)
from umbod.core.agent_tokens import (
    CreateAgent,
    DeleteAgentCredential,
    RotateAgentCredential,
    UpdateAgent,
    create_agent_credential_service,
)
from umbod.core.credential_expiry import NeverExpires, SystemCredentialClock
from umbod.core.group_grants.authorization import InvalidManagedCredential
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import (
    DEFAULT_TARGET_REGISTRY,
    GrantTargetRegistry,
    ManagedCredential,
)
from umbod.core.group_grants.sources import GrantTargetNotFound
from umbod.core.groups import GroupDeleted, GroupInstance
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    PersistenceOperationError,
    ReadSession,
    TransactionMode,
)
from umbod.core.skills import DatabasePublishedSkillReader, SkillRef
from umbod.core.skills.configuration import ConfiguredSkillSource
from umbod.core.skills.deletion import (
    SourceDeletionFailure,
    SourceDeletionTarget,
    delete_prepared_skill_source_in_session,
    prepare_delete_skill_source_in_session,
)
from umbod.core.skills.grant_store import DatabaseSkillGrantService, SkillGrantDelta
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.core.skills.target_grants import (
    InvalidSkillGrant,
    SkillGrantConflict,
    SkillGrantManagementService,
)


_ACCESS = AdministratorAccess("admins")
_ADMIN = AdministratorPrincipal(memberships=("admins",))


async def _issue(database: Database, *memberships: GroupInstance) -> ManagedCredential:
    credentials = create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    issued = await credentials.create(
        _ADMIN,
        CreateAgent(
            display_name="Bot", memberships=memberships, expires_at=NeverExpires.NEVER
        ),
    )
    identity = await credentials.verify_for_public_mcp(issued.token)
    return ManagedCredential(
        GrantTarget(kind="agent", target_id=identity.agent_id),
        identity.credential_id,
        identity.audience,
    )


async def _publish(database: Database) -> ConfiguredSkillSource:
    source = await configure_skill_source(database)
    await publish_skills(
        DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "approved", "triage"
    )
    return source


@pytest.mark.asyncio
async def test_invalid_inherited_policy_denies_management_and_runtime_even_when_disabled(
    database: Database,
) -> None:
    team = await register_skill_group(database, "team")
    agent = await _issue(database, team)
    registry = GrantTargetRegistry((DEFAULT_TARGET_REGISTRY.adapter(agent.target),))
    service = SkillGrantManagementService(database, _ACCESS, registry=registry)
    reader = DatabasePublishedSkillReader(database, registry=registry)
    with pytest.raises(GrantTargetNotFound):
        await service.read(_ADMIN, agent.target)
    with pytest.raises(GrantTargetNotFound):
        await reader.list_for_credential(agent)


@pytest.mark.asyncio
async def test_expiry_during_skills_projection_denies_approved_content(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = await _issue(database)
    source = await _publish(database)
    service = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    initial = await service.read(_ADMIN, agent.target)
    ref = SkillRef(source_id=source.id, name="triage")
    await service.replace(_ADMIN, agent.target, initial.etag, True, (ref,))
    expiry = datetime(2099, 1, 1, tzinfo=timezone.utc)
    credentials = create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    rotated = await credentials.rotate(
        _ADMIN, RotateAgentCredential(agent_id=agent.target.target_id, expires_at=expiry)
    )
    current = ManagedCredential(agent.target, rotated.metadata.credential_id, agent.audience)
    reader = DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY)
    clock = Mock(return_value=datetime(2098, 12, 31, tzinfo=timezone.utc))
    monkeypatch.setattr(SystemCredentialClock, "now", clock)
    approved = await reader.list_for_credential(current)
    assert [item.skill.name for item in approved] == [ref.name]
    read_session = database.read_session

    @asynccontextmanager
    async def expiring_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        clock.return_value = expiry

    monkeypatch.setattr(database, "read_session", expiring_session)
    with pytest.raises(InvalidManagedCredential):
        await reader.list_for_credential(current)
    assert clock.return_value == expiry


async def _skill_batch(database: Database) -> tuple[GrantTarget, tuple[SkillRef, ...]]:
    group = await register_skill_group(database, "team")
    agent = await _issue(database, group)
    source = await configure_skill_source(database)
    names = ("diagnose", "review", "triage")
    await publish_skills(
        DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "approved", *names
    )
    refs = tuple(SkillRef(source_id=source.id, name=name) for name in names)
    return agent.target, refs


@pytest.mark.asyncio
async def test_three_skill_grants_can_be_removed_and_restored(database: Database) -> None:
    target, refs = await _skill_batch(database)
    service = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    current = await service.read(_ADMIN, target)
    for direct in (refs, (), refs):
        saved = await service.replace(_ADMIN, target, current.etag, False, direct)
        current = await service.read(_ADMIN, target)
        assert saved.direct == current.direct == direct


@pytest.mark.asyncio
async def test_multiple_skill_additions_resolve_live_target_once_per_batch(database: Database) -> None:
    target, refs = await _skill_batch(database)
    agent = DEFAULT_TARGET_REGISTRY.adapter(target)
    resolve = AsyncMock(wraps=agent.resolve)
    registry = GrantTargetRegistry(tuple(
        replace(adapter, resolve=resolve) if adapter is agent else adapter
        for adapter in DEFAULT_TARGET_REGISTRY.adapters
    ))
    add = SkillGrantDelta(frozenset(refs), frozenset())
    remove = SkillGrantDelta(frozenset(), frozenset(refs))
    for delta, budget in ((add, 1), (remove, 0), (add, 1)):
        resolve.reset_mock()
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await delta.apply(session, target, registry=registry)
        assert resolve.await_count == budget


@pytest.mark.asyncio
async def test_marker_failure_rolls_back_direct_grants(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await _issue(database)
    source = await _publish(database)
    ref = SkillRef(source_id=source.id, name="triage")
    service = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    original = await service.read(_ADMIN, agent.target)

    async def unavailable(
        session: DatabaseSession,
        target: GrantTarget,
        domain: str,
        enabled: bool,
        *,
        registry: GrantTargetRegistry,
    ) -> None:
        raise PersistenceOperationError("Gate unavailable")

    monkeypatch.setattr(
        "umbod.core.skills.target_grants.set_domain_enabled", unavailable
    )
    with pytest.raises(PersistenceOperationError, match="Gate unavailable"):
        await service.replace(_ADMIN, agent.target, original.etag, True, (ref,))
    assert await service.read(_ADMIN, agent.target) == original


@pytest.mark.asyncio
async def test_gate_covers_staged_direct_and_overlapping_current_and_future_memberships(
    database: Database,
) -> None:
    first = await register_skill_group(database, "alpha")
    second = await register_skill_group(database, "beta")
    agent = await _issue(database, first)
    source = await _publish(database)
    ref = SkillRef(source_id=source.id, name="triage")
    groups = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await groups.grant(first, ref) is True
    assert await groups.grant(second, ref) is True
    reader = DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY)
    service = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    current = await service.read(_ADMIN, agent.target)
    assert not current.enabled and current.requires_opt_in
    staged = await service.replace(_ADMIN, agent.target, current.etag, False, (ref,))
    assert staged.direct == (ref,) and staged.effective == ()
    assert await reader.list_for_credential(agent) == ()
    enabled = await service.replace(_ADMIN, agent.target, staged.etag, True, (ref,))
    assert enabled.effective == (ref,)
    credentials = create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    updated = await credentials.update(
        _ADMIN,
        UpdateAgent(
            agent_id=agent.target.target_id,
            display_name="Renamed",
            memberships=(first, second),
            expected_revision=1,
        ),
    )
    with pytest.raises(SkillGrantConflict):
        await service.replace(_ADMIN, agent.target, enabled.etag, True, ())
    both = await service.read(_ADMIN, agent.target)
    assert [(row.instance_id, row.skills) for row in both.inherited] == [
        (first.instance_id, (ref,)),
        (second.instance_id, (ref,)),
    ]
    assert both.direct == both.effective == (ref,)
    inherited = await service.replace(_ADMIN, agent.target, both.etag, True, ())
    assert inherited.direct == () and inherited.effective == (ref,)
    await preview_skills(
        DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "pending", "triage"
    )
    for memberships in ((second,), ()):
        updated = await credentials.update(
            _ADMIN,
            UpdateAgent(
                agent_id=agent.target.target_id,
                display_name="Renamed",
                memberships=memberships,
                expected_revision=updated.revision,
            ),
        )
        visible = await reader.list_for_credential(agent)
        assert tuple(item.source_id for item in visible) == (
            (source.id,) if memberships else ()
        )
        assert all(item.skill.skill_md.endswith(b"approved\n") for item in visible)


@pytest.mark.asyncio
async def test_invalid_or_stale_replacements_never_partially_change_gate_or_direct(
    database: Database,
) -> None:
    agent = await _issue(database)
    source = await _publish(database)
    service = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    original = await service.read(_ADMIN, agent.target)
    ref = SkillRef(source_id=source.id, name="triage")
    for invalid in (ref, SkillRef(source_id=source.id, name="unpublished")):
        with pytest.raises(InvalidSkillGrant):
            await service.replace(
                _ADMIN, agent.target, original.etag, True, (ref, invalid)
            )
        assert await service.read(_ADMIN, agent.target) == original
    enabled = await service.replace(_ADMIN, agent.target, original.etag, True, ())
    assert enabled.effective == ()
    with pytest.raises(SkillGrantConflict):
        await service.replace(_ADMIN, agent.target, original.etag, False, (ref,))
    assert await service.read(_ADMIN, agent.target) == enabled
    saved = await service.replace(_ADMIN, agent.target, enabled.etag, True, (ref,))
    with pytest.raises(SkillGrantConflict):
        await service.replace(_ADMIN, agent.target, enabled.etag, False, ())
    disabled = await service.replace(_ADMIN, agent.target, saved.etag, False, (ref,))
    assert disabled.direct == (ref,) and disabled.effective == ()
    assert (
        await DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY).list_for_credential(agent)
        == ()
    )


@pytest.mark.asyncio
async def test_configuration_and_publication_versions_fence_edits_without_changing_refs(
    database: Database,
) -> None:
    agent = await _issue(database)
    source = await _publish(database)
    ref = SkillRef(source_id=source.id, name="triage")
    service = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    original = await service.read(_ADMIN, agent.target)
    revised = await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).replace(
        source.id,
        source.configuration_version,
        source.source.model_copy(update={"name": "Renamed"}),
    )
    assert isinstance(revised, ConfiguredSkillSource)
    stale = await service.read(_ADMIN, agent.target)
    assert stale.etag != original.etag
    with pytest.raises(SkillGrantConflict):
        await service.replace(_ADMIN, agent.target, stale.etag, True, (ref,))
    assert await service.read(_ADMIN, agent.target) == stale
    await publish_skills(
        DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), revised, "updated", "triage"
    )
    with pytest.raises(SkillGrantConflict):
        await service.replace(_ADMIN, agent.target, stale.etag, True, (ref,))


@pytest.mark.asyncio
async def test_rotated_or_revoked_credential_cannot_reuse_grants_but_admin_can_edit_until_removal(
    database: Database,
) -> None:
    agent = await _issue(database)
    source = await _publish(database)
    service = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    initial = await service.read(_ADMIN, agent.target)
    ref = SkillRef(source_id=source.id, name="triage")
    saved = await service.replace(_ADMIN, agent.target, initial.etag, True, (ref,))
    reader = DatabasePublishedSkillReader(database, registry=DEFAULT_TARGET_REGISTRY)
    approved = await reader.list_for_credential(agent)
    assert len(approved) == 1
    credentials = create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    rotated = await credentials.rotate(
        _ADMIN,
        RotateAgentCredential(
            agent_id=agent.target.target_id, expires_at=NeverExpires.NEVER
        ),
    )
    with pytest.raises(InvalidManagedCredential):
        await reader.list_for_credential(agent)
    identity = await credentials.verify_for_public_mcp(rotated.token)
    current = ManagedCredential(agent.target, identity.credential_id, identity.audience)
    assert await reader.list_for_credential(current) == approved
    assert await credentials.revoke(_ADMIN, identity.agent_id)
    with pytest.raises(InvalidManagedCredential):
        await reader.list_for_credential(current)
    staged = await service.replace(_ADMIN, agent.target, saved.etag, False, (ref,))
    assert staged.direct == (ref,)
    await credentials.delete_revoked(
        _ADMIN,
        DeleteAgentCredential(
            agent_id=identity.agent_id, credential_id=identity.credential_id
        ),
    )
    with pytest.raises(GrantTargetNotFound):
        await service.replace(_ADMIN, agent.target, staged.etag, True, (ref,))


@pytest.mark.asyncio
async def test_managed_skill_grants_require_administrator_and_managed_policy(
    database: Database,
) -> None:
    agent = await _issue(database)
    group = await register_skill_group(database, "team")
    target = GrantTarget(kind="group", target_id=group.instance_id)
    service = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    original = await service.read(_ADMIN, agent.target)
    unauthorized = AdministratorPrincipal(memberships=())
    with pytest.raises(AdministratorAccessDenied):
        await service.read(unauthorized, agent.target)
    with pytest.raises(AdministratorAccessDenied):
        await service.replace(unauthorized, agent.target, original.etag, True, ())
    with pytest.raises(GrantTargetNotFound):
        await service.read(_ADMIN, target)
    with pytest.raises(GrantTargetNotFound):
        await service.replace(_ADMIN, target, original.etag, True, ())


@pytest.mark.asyncio
async def test_deletion_detects_recipient_change_and_pruning_preserves_other_sources_and_gate(
    database: Database,
) -> None:
    team = await register_skill_group(database, "team")
    agent = await _issue(database)
    source = await _publish(database)
    other = await _publish(database)
    ref = SkillRef(source_id=source.id, name="triage")
    unrelated = SkillRef(source_id=other.id, name="triage")
    service = SkillGrantManagementService(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    groups = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await groups.grant(team, ref) is True
    async with database.read_session() as session:
        prepared = await prepare_delete_skill_source_in_session(
            session, source.id, source.configuration_version,
            registry=DEFAULT_TARGET_REGISTRY,
        )
    assert isinstance(prepared, SourceDeletionTarget) and prepared.grant_count == 1
    initial = await service.read(_ADMIN, agent.target)
    await service.replace(_ADMIN, agent.target, initial.etag, True, (ref, unrelated))
    assert await groups.revoke(team, ref) is True
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert (
            await delete_prepared_skill_source_in_session(session, prepared, registry=DEFAULT_TARGET_REGISTRY)
            is SourceDeletionFailure.CHANGED
        )
        refreshed = await prepare_delete_skill_source_in_session(
            session, source.id, source.configuration_version,
            registry=DEFAULT_TARGET_REGISTRY,
        )
        assert (
            isinstance(refreshed, SourceDeletionTarget) and refreshed.grant_count == 1
        )
    assert await groups.grant(team, ref) is True
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, source, "empty")
    await publish_skills(snapshots, source, "restored", "triage")
    assert await groups.list_for_group(team) == ()
    assert await delete_group(database, team.group_id) == GroupDeleted()
    remaining = await service.read(_ADMIN, agent.target)
    assert remaining.direct == remaining.effective == (unrelated,)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        reviewed = await prepare_delete_skill_source_in_session(
            session, other.id, other.configuration_version,
            registry=DEFAULT_TARGET_REGISTRY,
        )
        assert isinstance(reviewed, SourceDeletionTarget) and reviewed.grant_count == 1
        assert await delete_prepared_skill_source_in_session(session, reviewed, registry=DEFAULT_TARGET_REGISTRY) is True
    final = await service.read(_ADMIN, agent.target)
    assert final.direct == () and final.enabled
