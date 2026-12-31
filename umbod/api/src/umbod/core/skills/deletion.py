from enum import StrEnum
from hashlib import sha256
from typing import Literal, cast
from uuid import UUID

from pydantic import ConfigDict, Field as ModelField

from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.persistence import (
    DatabaseSession, Equals, Field, Fields, Query, ReadSession, Unordered,
)
from umbod.proxies import Model

from .configuration import ConfigurationVersion, SkillSourceConfigurationFailure
from .grant_cleanup import source_grants
from .snapshot_schema import (
    PENDING_SKILL_CANDIDATE_ID, PENDING_SKILL_SNAPSHOT_TABLE, PENDING_SKILL_SOURCE_ID, PendingSkillSnapshotRow,
)
from .snapshot_store import source_baseline
from .store import delete_source_in_session, get_source_in_session


class SourceDeletionFailure(StrEnum):
    MISSING = "skill_source_not_found"
    CHANGED = "skill_source_changed"


class SourceDeletionTarget(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: UUID
    name: str
    configuration_version: ConfigurationVersion
    publication_version: int = ModelField(strict=True, ge=0)
    pending: UUID | Literal["none"]
    grant_count: int = ModelField(strict=True, ge=0)
    grant_revision: str = ModelField(pattern="^[0-9a-f]{64}$")


class _Pending(Model):
    candidate_id: UUID


async def prepare_delete_skill_source_in_session(
    session: ReadSession, source_id: UUID, expected_configuration_version: ConfigurationVersion,
    *, registry: GrantTargetRegistry,
) -> SourceDeletionTarget | SourceDeletionFailure:
    source = await get_source_in_session(session, source_id)
    if isinstance(source, SkillSourceConfigurationFailure):
        return SourceDeletionFailure.MISSING
    baseline = await source_baseline(session, source)
    if baseline.configuration_version != expected_configuration_version:
        return SourceDeletionFailure.CHANGED
    pending = await session.find_one(
        PENDING_SKILL_SNAPSHOT_TABLE,
        Query(
            Equals(cast(Field[PendingSkillSnapshotRow, object], PENDING_SKILL_SOURCE_ID), source.id),
            Fields(_Pending, (cast(Field[PendingSkillSnapshotRow, object], PENDING_SKILL_CANDIDATE_ID),)),
            Unordered(),
        ),
    )
    grants = await source_grants(session, source_id, registry=registry)
    revision = sha256("\n".join(sorted(row.model_dump_json() for row in grants)).encode()).hexdigest()
    return SourceDeletionTarget(
        source_id=source_id, name=source.definition.root.name, configuration_version=baseline.configuration_version,
        publication_version=baseline.publication_version,
        pending="none" if pending is None else pending.candidate_id, grant_count=len(grants), grant_revision=revision,
    )


async def recheck_skill_source_deletion_in_session(
    session: ReadSession, target: SourceDeletionTarget, *, registry: GrantTargetRegistry
) -> SourceDeletionTarget | SourceDeletionFailure:
    current = await prepare_delete_skill_source_in_session(session, target.source_id, target.configuration_version, registry=registry)
    if isinstance(current, SourceDeletionFailure):
        return current
    return current if current == target else SourceDeletionFailure.CHANGED


async def delete_prepared_skill_source_in_session(
    session: DatabaseSession, target: SourceDeletionTarget, *, registry: GrantTargetRegistry
) -> Literal[True] | SourceDeletionFailure:
    current = await recheck_skill_source_deletion_in_session(session, target, registry=registry)
    if isinstance(current, SourceDeletionFailure):
        return current
    await delete_source_in_session(
        session, current.source_id, current.grant_count, registry=registry
    )
    return True
