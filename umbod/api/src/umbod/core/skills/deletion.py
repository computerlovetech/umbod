from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from typing import Literal, cast
from uuid import UUID

from pydantic import ConfigDict

from umbod.core.persistence import (
    AllFields, Database, Equals, Field, Fields, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError, Query, ReadSession, TransactionMode, Unordered,
)
from umbod.proxies import Model

from .configuration import SkillSourceConfigurationFailure
from .grant_schema import GRANT_SOURCE_ID, SKILL_GROUP_GRANT_TABLE, SkillGroupGrantRow
from .snapshot_schema import (
    PENDING_SKILL_CANDIDATE_ID, PENDING_SKILL_SNAPSHOT_TABLE, PENDING_SKILL_SOURCE_ID, PendingSkillSnapshotRow,
)
from .snapshot_store import source_baseline
from .store import delete_source_in_session, get_source_in_session


class SourceDeletionFailure(StrEnum):
    MISSING = "skill_source_not_found"
    CHANGED = "skill_source_changed"
    UNAVAILABLE = "skill_source_deletion_unavailable"
    UNCONFIRMED = "skill_source_deletion_unconfirmed"


class SourceDeletionTarget(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: UUID
    name: str
    configuration_version: int
    publication_version: int
    pending: UUID | Literal["none"]
    grant_count: int
    grant_revision: str


class _Pending(Model):
    candidate_id: UUID


_STORAGE_ERRORS = (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError)


async def _target(session: ReadSession, identifier: UUID, version: int) -> SourceDeletionTarget | SourceDeletionFailure:
    source_id = str(identifier)
    source = await get_source_in_session(session, identifier)
    if isinstance(source, SkillSourceConfigurationFailure):
        return SourceDeletionFailure.MISSING
    baseline = await source_baseline(session, source)
    if baseline.configuration_version != version:
        return SourceDeletionFailure.CHANGED
    pending = await session.find_one(
        PENDING_SKILL_SNAPSHOT_TABLE,
        Query(
            Equals(cast(Field[PendingSkillSnapshotRow, object], PENDING_SKILL_SOURCE_ID), source_id),
            Fields(_Pending, (cast(Field[PendingSkillSnapshotRow, object], PENDING_SKILL_CANDIDATE_ID),)),
            Unordered(),
        ),
    )
    grants: Sequence[SkillGroupGrantRow] = await session.find_many(
        SKILL_GROUP_GRANT_TABLE, Query(Equals(cast(Field[SkillGroupGrantRow, object], GRANT_SOURCE_ID), source_id), AllFields(), Unordered()),
    )
    revision = sha256("\n".join(sorted(row.model_dump_json() for row in grants)).encode()).hexdigest()
    return SourceDeletionTarget(
        source_id=identifier, name=source.definition.root.name, configuration_version=version, publication_version=baseline.publication_version,
        pending="none" if pending is None else pending.candidate_id, grant_count=len(grants), grant_revision=revision,
    )


@dataclass(frozen=True, slots=True)
class SkillSourceDeletion:
    database: Database

    async def prepare(self, source_id: UUID, version: int) -> SourceDeletionTarget | SourceDeletionFailure:
        try:
            async with self.database.read_session() as session:
                return await _target(session, source_id, version)
        except _STORAGE_ERRORS:
            return SourceDeletionFailure.UNAVAILABLE

    async def delete(self, target: SourceDeletionTarget) -> Literal[True] | SourceDeletionFailure:
        try:
            async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                current = await _target(session, target.source_id, target.configuration_version)
                if current != target:
                    return SourceDeletionFailure.CHANGED
                await delete_source_in_session(session, str(target.source_id))
        except _STORAGE_ERRORS:
            return SourceDeletionFailure.UNCONFIRMED
        return True
