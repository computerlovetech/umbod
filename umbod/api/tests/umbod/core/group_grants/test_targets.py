from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.support.explicit_group_grants import (
    ArtifactGrant,
    ArtifactResource,
    add_artifact_grant,
    artifact_store,
    register_group_instance,
)
from tests.support.groups import delete_group
from umbod.core.agent_tokens.models import (
    AgentCredentialMetadata,
    AgentCredentialStatus,
    StoredAgentCredential,
)
from umbod.core.agent_tokens.store import DatabaseAgentCredentialStore
from umbod.core.credential_expiry import NeverExpires
from umbod.core.group_grants import (
    AgentGrantTarget,
    GrantAddition,
    GrantTarget,
    GroupGrantTarget,
)
from umbod.core.group_grants.authorization import (
    InvalidManagedCredential,
    authorize_in_session,
    ensure_unexpired,
)
from umbod.core.group_grants.gates import domain_enabled, set_domain_enabled
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry, ManagedCredential
from umbod.core.group_grants.schema import GRANT_TABLE, GrantRow
from umbod.core.group_grants.sources import (
    GrantSources,
    GrantTargetNotFound,
    StaleGrantSources,
    resolve_grant_sources,
)
from umbod.core.group_grants.store import delete_explicit_grants_for_target
from umbod.core.groups import GroupDeleted, GroupInstance
from umbod.core.persistence import (
    Database,
    PersistenceDecodingError,
    TransactionMode,
    UpsertCommand,
)


pytestmark = pytest.mark.asyncio


def _credential(
    target: GrantTarget, memberships: tuple[GroupInstance, ...], *, removed: bool
) -> StoredAgentCredential:
    return StoredAgentCredential(
        metadata=AgentCredentialMetadata(
            agent_id=target.target_id,
            display_name="agent",
            memberships=memberships,
            revision=1,
            credential_id=uuid4().hex,
            expires_at=NeverExpires.NEVER,
            status=AgentCredentialStatus.REVOKED,
        ),
        removed=removed,
        digest="a" * 64,
    )


def _assignment(target: GrantTarget) -> ArtifactGrant:
    return ArtifactGrant(
        target=target,
        resource=ArtifactResource(kind="artifact", collection="one", name="item"),
        action="read",
    )


async def test_batch_validates_every_grant_and_exact_target_before_writing(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    grant = _assignment(GroupGrantTarget(kind="group", instance_id=group.instance_id))
    other = await register_group_instance(database, "other")
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = artifact_store(session)
        with pytest.raises(ValueError, match="at least one grant"):
            await store.add_many(())
        with pytest.raises(ValidationError):
            await store.add_many(
                (grant, grant.model_copy(update={"action": "invalid"}))
            )
        for target in (
            GroupGrantTarget(kind="group", instance_id=other.instance_id),
            AgentGrantTarget(kind="agent", agent_id=group.instance_id),
        ):
            with pytest.raises(ValueError, match="single target"):
                await store.add_many((grant, _assignment(target)))
        assert await store.list_for_scope("") == ()


async def test_corrupted_discriminator_cannot_redirect_reads_or_cleanup(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
    invalid = AgentGrantTarget(kind="agent", agent_id=group.instance_id).model_copy(
        update={"kind": " group"}
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = artifact_store(session)
        assert await store.add(_assignment(target)) is GrantAddition.STORED
        with pytest.raises(ValidationError):
            await store.list_for_target(invalid)
        with pytest.raises(ValidationError):
            await delete_explicit_grants_for_target(session, invalid, registry=DEFAULT_TARGET_REGISTRY)
        assert await store.list_for_target(target) == (_assignment(target),)


async def test_matching_ids_do_not_share_assignments_or_block_group_deletion(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
    agent = AgentGrantTarget(kind="agent", agent_id=group.instance_id)
    assert await DatabaseAgentCredentialStore(database, registry=DEFAULT_TARGET_REGISTRY).insert(
        _credential(agent, (), removed=False)
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = artifact_store(session)
        for owner in (target, agent):
            grant = _assignment(owner)
            assert await store.add(grant) is GrantAddition.STORED
            assert await store.add(grant) is GrantAddition.STORED
            assert await store.list_for_target(owner) == (grant,)
        await delete_explicit_grants_for_target(session, agent, registry=DEFAULT_TARGET_REGISTRY)
        assert await store.list_for_target(agent) == ()
        assert await store.list_for_target(target) == (_assignment(target),)
        assert await store.add(_assignment(agent)) is GrantAddition.STORED
        assert await store.revoke(_assignment(target))
        assert await store.list_for_target(agent) == (_assignment(agent),)
    assert await delete_group(database, group.group_id) == GroupDeleted()


@pytest.mark.parametrize("removed", [False, True], ids=["unknown", "removed"])
async def test_absent_agent_cannot_receive_assignments(
    database: Database, removed: bool
) -> None:
    agent = AgentGrantTarget(kind="agent", agent_id=uuid4().hex)
    if removed:
        assert await DatabaseAgentCredentialStore(database, registry=DEFAULT_TARGET_REGISTRY).insert(
            _credential(agent, (), removed=True)
        )
    assert (
        await add_artifact_grant(database, _assignment(agent))
        is GrantAddition.TARGET_NOT_FOUND
    )
    async with database.read_session() as session:
        with pytest.raises(GrantTargetNotFound):
            await resolve_grant_sources(session, agent, registry=DEFAULT_TARGET_REGISTRY)


async def test_replacing_one_membership_invalidates_the_complete_source_set(
    database: Database,
) -> None:
    first = await register_group_instance(database, "first")
    second = await register_group_instance(database, "second")
    target = GroupGrantTarget(kind="group", instance_id=first.instance_id)
    agent = AgentGrantTarget(kind="agent", agent_id=uuid4().hex)
    assert await DatabaseAgentCredentialStore(database, registry=DEFAULT_TARGET_REGISTRY).insert(
        _credential(agent, (second, first), removed=False)
    )
    async with database.read_session() as session:
        assert await resolve_grant_sources(session, target, registry=DEFAULT_TARGET_REGISTRY) == GrantSources(
            target, (), first
        )
        assert await resolve_grant_sources(session, agent, registry=DEFAULT_TARGET_REGISTRY) == GrantSources(
            agent, (first, second)
        )
    assert await delete_group(database, first.group_id) == GroupDeleted()
    await register_group_instance(database, first.group_id)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        with pytest.raises(GrantTargetNotFound):
            await resolve_grant_sources(session, target, registry=DEFAULT_TARGET_REGISTRY)
        with pytest.raises(StaleGrantSources):
            await resolve_grant_sources(session, agent, registry=DEFAULT_TARGET_REGISTRY)
        store = artifact_store(session)
        with pytest.raises(StaleGrantSources):
            await store.add_many((_assignment(agent),))
        assert (
            await store.add_many((_assignment(target),))
            is GrantAddition.TARGET_NOT_FOUND
        )
        assert await store.list_for_scope("") == ()


async def test_authorization_requires_registered_agent_current_credential_and_fresh_memberships(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    target = AgentGrantTarget(kind="agent", agent_id=uuid4().hex)
    record = _credential(target, (group,), removed=False)
    active = record.metadata.model_copy(update={"status": AgentCredentialStatus.ACTIVE})
    store = DatabaseAgentCredentialStore(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await store.insert(record.model_copy(update={"metadata": active}))
    credential = ManagedCredential(target, active.credential_id, "umbod:mcp")
    async with database.read_session() as session:
        context = await authorize_in_session(session, credential, registry=DEFAULT_TARGET_REGISTRY)
        invalid_target = target.model_copy(update={"target_id": "not-an-id"})
        for invalid in (
            replace(credential, credential_id=uuid4().hex),
            replace(credential, target=invalid_target),
            replace(credential, audience="other"),
        ):
            with pytest.raises(InvalidManagedCredential):
                await authorize_in_session(session, invalid, registry=DEFAULT_TARGET_REGISTRY)
        with pytest.raises(InvalidManagedCredential):
            await authorize_in_session(session, credential, registry=GrantTargetRegistry(()))
    assert context.credential == credential
    assert context.sources.all_targets == (
        target,
        GroupGrantTarget(kind="group", instance_id=group.instance_id),
    )
    assert context.expires_at is NeverExpires.NEVER
    with pytest.raises(InvalidManagedCredential):
        ensure_unexpired(replace(context, expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc)))
    assert await delete_group(database, group.group_id) == GroupDeleted()
    await register_group_instance(database, group.group_id)
    async with database.read_session() as session:
        with pytest.raises(InvalidManagedCredential):
            await authorize_in_session(session, credential, registry=DEFAULT_TARGET_REGISTRY)


async def test_stale_membership_blocks_gate_changes_but_not_revoked_agent_removal(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    target = AgentGrantTarget(kind="agent", agent_id=uuid4().hex)
    record = _credential(target, (group,), removed=False)
    store = DatabaseAgentCredentialStore(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await store.insert(record)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert not await domain_enabled(session, target, "skills", registry=DEFAULT_TARGET_REGISTRY)
        await set_domain_enabled(session, target, "skills", True, registry=DEFAULT_TARGET_REGISTRY)
    assert await delete_group(database, group.group_id) == GroupDeleted()
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        with pytest.raises(StaleGrantSources):
            await set_domain_enabled(session, target, "skills", False, registry=DEFAULT_TARGET_REGISTRY)
        assert await domain_enabled(session, target, "skills", registry=DEFAULT_TARGET_REGISTRY)
    metadata = record.metadata.model_copy(update={"revision": 2})
    removed = record.model_copy(update={"metadata": metadata, "removed": True})
    assert await store.compare_and_replace(record, lambda: removed)
    async with database.read_session() as session:
        assert not await domain_enabled(session, target, "skills", registry=DEFAULT_TARGET_REGISTRY)


async def test_noncanonical_stored_resource_is_not_an_assignment(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
    row = GrantRow(
        target_kind=target.kind,
        target_id=target.target_id,
        resource_kind="artifact",
        resource_scope="",
        resource_key='{"name":"item","kind":"artifact","collection":"one"}',
        action="read",
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(GRANT_TABLE, UpsertCommand(key=row.key(), row=row))
        with pytest.raises(PersistenceDecodingError):
            await artifact_store(session).list_for_target(target)
