from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.support.skill_grant_persistence import (
    preview_skills,
    publish_skills,
    register_skill_group,
)
from tests.support.skill_snapshot_persistence import skill_source_definition, skill_source_snapshot
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import (
    Database,
    DeleteQuery,
    Equals,
    InsertCommand,
    PersistenceOperationError,
    ReadSession,
    TransactionMode,
)
from umbod.core.skills.configuration import ConfiguredSkillSource
from umbod.core.skills.grant_catalogue import (
    SkillGrantCatalogue,
    SkillGrantCatalogueFailure,
    SkillGrantCatalogueReader,
)
from umbod.core.skills.grant_catalogue_store import DatabaseSkillGrantCatalogueReader
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillRef
from umbod.core.skills.schema import SKILL_SOURCE_TABLE, SkillSourceRow, StoredSkillSourceDefinition
from umbod.core.skills.snapshot_schema import (
    PUBLISHED_SKILL_SNAPSHOT_TABLE,
    PUBLISHED_SKILL_SOURCE_ID,
    PublishedSkillSnapshotRow,
)
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore


async def _configure(database: Database, label: str) -> ConfiguredSkillSource:
    source = await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).create(
        skill_source_definition("main").model_copy(update={"name": label})
    )
    assert isinstance(source, ConfiguredSkillSource)
    return source


@pytest.mark.asyncio
async def test_catalogue_orders_source_ids_and_names_and_isolates_explicit_grants(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    earliest, first, second = sorted(
        [await _configure(database, "Alpha") for _ in range(3)],
        key=lambda source: source.id,
    )
    zeta = await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).replace(
        earliest.id,
        earliest.configuration_version,
        earliest.source.model_copy(update={"name": "Zeta"}),
    )
    assert isinstance(zeta, ConfiguredSkillSource)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, zeta, "zeta", "triage")
    await publish_skills(snapshots, second, "second", "triage")
    await publish_skills(snapshots, first, "first", "triage", "review")
    team = await register_skill_group(database, " Team/Operations ")
    other = await register_skill_group(database, "Team/Operations")
    grants = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await grants.grant(team, SkillRef(source_id=first.id, name="triage")) is True
    assert (
        await grants.grant(other, SkillRef(source_id=second.id, name="triage")) is True
    )
    catalogue: SkillGrantCatalogueReader = DatabaseSkillGrantCatalogueReader(database, registry=DEFAULT_TARGET_REGISTRY)

    open_session = database.read_session
    read_sessions = 0
    reads = 0

    @asynccontextmanager
    async def track_reads() -> AsyncIterator[ReadSession]:
        nonlocal read_sessions, reads
        read_sessions += 1
        async with open_session() as session:
            read_many = AsyncMock(wraps=session.find_many)
            with monkeypatch.context() as tracking:
                tracking.setattr(session, "find_many", read_many)
                yield session
            reads += read_many.await_count

    monkeypatch.setattr(database, "read_session", track_reads)
    result = await catalogue.list_for_group(team.group_id)

    assert (read_sessions, reads) == (1, 4)

    assert isinstance(result, SkillGrantCatalogue)
    assert result.group_id == team.group_id
    assert [
        (item.source_label, item.source_id, item.name, item.granted)
        for item in result.items
    ] == [
        ("Zeta", zeta.id, "triage", False),
        ("Alpha", first.id, "review", False),
        ("Alpha", first.id, "triage", True),
        ("Alpha", second.id, "triage", False),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("new_ref,granted", [("main", True), ("other", False)])
async def test_catalogue_keeps_last_approval_after_edits_without_showing_previews(
    database: Database,
    new_ref: str,
    granted: bool,
) -> None:
    source = await _configure(database, "Original")
    unpublished = await _configure(database, "Unpublished")
    group = await register_skill_group(database, "team")
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, source, "approved", "triage")
    assert (
        await DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY).grant(
            group, SkillRef(source_id=source.id, name="triage")
        )
        is True
    )
    replacement = skill_source_definition(new_ref).model_copy(
        update={"name": "Renamed"}
    )
    revised = await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).replace(
        source.id, source.configuration_version, replacement
    )
    assert isinstance(revised, ConfiguredSkillSource)
    await preview_skills(snapshots, revised, "preview", "draft")
    await preview_skills(snapshots, unpublished, "other-preview", "never-published")

    result = await DatabaseSkillGrantCatalogueReader(database, registry=DEFAULT_TARGET_REGISTRY).list_for_group(
        group.group_id
    )

    assert isinstance(result, SkillGrantCatalogue)
    assert result.model_dump(mode="json") == {
        "group_id": group.group_id,
        "group_instance_id": group.instance_id,
        "items": [
            {
                "source_id": str(source.id),
                "source_label": "Renamed",
                "name": "triage",
                "description": "Work instructions",
                "granted": granted,
            }
        ],
    }


@pytest.mark.asyncio
async def test_catalogue_rejects_matching_source_and_publication_with_unhyphenated_uuid(
    database: Database,
) -> None:
    source_id = uuid4().hex
    source = SkillSourceRow(
        id=source_id,
        configuration_version=1,
        definition=StoredSkillSourceDefinition(skill_source_definition("main")),
    )
    publication = PublishedSkillSnapshotRow(
        source_id=source_id,
        configuration_version=1,
        publication_version=1,
        snapshot=skill_source_snapshot("live"),
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await session.insert(SKILL_SOURCE_TABLE, InsertCommand(row=source))
        assert await session.insert(
            PUBLISHED_SKILL_SNAPSHOT_TABLE, InsertCommand(row=publication)
        )

    reader = DatabaseSkillGrantCatalogueReader(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await reader.list_published() is SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE


@pytest.mark.asyncio
async def test_failed_read_session_does_not_return_partial_catalogue(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = await register_skill_group(database, "team")
    open_session = database.read_session

    @asynccontextmanager
    async def failed_session() -> AsyncIterator[ReadSession]:
        async with open_session() as session:
            yield session
            raise PersistenceOperationError("private storage diagnostic")

    monkeypatch.setattr(database, "read_session", failed_session)

    result = await DatabaseSkillGrantCatalogueReader(database, registry=DEFAULT_TARGET_REGISTRY).list_for_group(
        group.group_id
    )

    assert result is SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE


@pytest.mark.asyncio
async def test_catalogue_rejects_an_assignment_without_a_matching_publication(
    database: Database,
) -> None:
    source = await _configure(database, "Team skills")
    group = await register_skill_group(database, "team")
    await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "live", "triage")
    assert (
        await DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY).grant(
            group, SkillRef(source_id=source.id, name="triage")
        )
        is True
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(
            PUBLISHED_SKILL_SNAPSHOT_TABLE,
            DeleteQuery(Equals(PUBLISHED_SKILL_SOURCE_ID, str(source.id))),
        )

    result = await DatabaseSkillGrantCatalogueReader(database, registry=DEFAULT_TARGET_REGISTRY).list_for_group(
        group.group_id
    )

    assert result is SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE
