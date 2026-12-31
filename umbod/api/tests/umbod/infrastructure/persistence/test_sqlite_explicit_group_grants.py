from contextlib import closing
from pathlib import Path
from sqlite3 import connect

import pytest

from tests.persistence_runtime import create_sqlite_runtime, prepared_sqlite_runtime
from tests.support.explicit_group_grants import (
    ArtifactGrant,
    ArtifactResource,
    add_while_deleting_group,
    artifact_reader,
    register_group_instance,
)
from tests.support.skill_grant_persistence import publish_skills
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.umbod.infrastructure.persistence.legacy_sqlite import RESTORE_UNVERSIONED_SCHEMA
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.group_grants.models import GroupGrantTarget
from umbod.core.groups import GroupInUse
from umbod.core.persistence import PersistenceDecodingError
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills import SkillRef
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


@pytest.mark.asyncio
async def test_sqlite_adds_shared_table_and_preserves_legacy_grants(
    tmp_path: Path,
) -> None:
    path = tmp_path / "existing.sqlite3"
    initial = await prepared_sqlite_runtime(path)
    try:
        group = await register_group_instance(initial.database, "team")
        source = await configure_skill_source(initial.database)
        await publish_skills(
            DatabaseSkillSnapshotStore(initial.database, registry=DEFAULT_TARGET_REGISTRY), source, "live", "triage"
        )
        ref = SkillRef(source_id=source.id, name="triage")
        assert (
            await DatabaseSkillGrantService(initial.database, registry=DEFAULT_TARGET_REGISTRY).grant(group, ref) is True
        )
    finally:
        await initial.shutdown()
    with closing(connect(path, autocommit=True)) as connection:
        connection.executescript(RESTORE_UNVERSIONED_SCHEMA).close()

    grant = ArtifactGrant(
        target=GroupGrantTarget(kind="group", instance_id=group.instance_id),
        action="read",
        resource=ArtifactResource(
            kind="artifact", collection="Policy", name="Résumé \\ 2026"
        ),
    )
    prepared = await prepared_sqlite_runtime(path)
    try:
        async with prepared.database.read_session() as session:
            assert (
                await artifact_reader(session).list_for_target(grant.target) == ()
            )
        contender = await prepared_sqlite_runtime(path)
        try:
            assert (
                await add_while_deleting_group(
                    prepared.database, contender.database, group, grant
                )
                == GroupInUse()
            )
        finally:
            await contender.shutdown()
    finally:
        await prepared.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        async with reopened.database.read_session() as session:
            assert await artifact_reader(session).list_for_target(grant.target) == (
                grant,
            )
        assert await DatabaseSkillGrantService(reopened.database, registry=DEFAULT_TARGET_REGISTRY).list_for_group(
            group
        ) == (ref,)
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("statement", (
    "CREATE TABLE explicit_group_grants (group_instance_id TEXT, resource_kind TEXT, resource_key TEXT, action TEXT)",
    "CREATE TABLE messaging_subscription_grants (publisher_issuer TEXT, publisher_subject TEXT, recipient_issuer TEXT, recipient_subject TEXT)",
))
async def test_sqlite_readiness_rejects_grant_table_without_primary_key(
    tmp_path: Path, statement: str,
) -> None:
    path = tmp_path / "incompatible.sqlite3"
    with closing(connect(path, autocommit=True)) as connection:
        connection.execute(statement).close()

    runtime = create_sqlite_runtime(path)
    try:
        with pytest.raises(PersistenceStartupError, match="incompatible primary key"):
            await runtime.readiness.ensure_ready()
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_sqlite_rejects_noncanonical_stored_resource_identity(
    tmp_path: Path,
) -> None:
    path = tmp_path / "corrupt.sqlite3"
    runtime = await prepared_sqlite_runtime(path)
    try:
        group = await register_group_instance(runtime.database, "team")
        with closing(connect(path, autocommit=True)) as connection:
            connection.execute(
                "INSERT INTO explicit_grants "
                "(target_kind, target_id, resource_kind, resource_key, action, resource_scope) VALUES ('group', ?, ?, ?, ?, '')",
                (
                    group.instance_id,
                    "artifact",
                    '{"kind": "artifact", "collection": "a", "name": "b"}',
                    "read",
                ),
            ).close()

        async with runtime.database.read_session() as session:
            with pytest.raises(PersistenceDecodingError):
                await artifact_reader(session).list_for_target(
                    GroupGrantTarget(kind="group", instance_id=group.instance_id)
                )
    finally:
        await runtime.shutdown()
