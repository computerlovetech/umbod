from typing import cast
from uuid import uuid4

from pydantic import PositiveInt

from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    Field,
    Fields,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)
from umbod.proxies import Model

from .grant_cleanup import prune_skill_grants
from .schema import SKILL_SOURCE_ID, SKILL_SOURCE_TABLE, SkillSourceRow
from .snapshot_schema import (
    PENDING_SKILL_CANDIDATE_ID,
    PENDING_SKILL_SNAPSHOT_TABLE,
    PENDING_SKILL_SOURCE_ID,
    PUBLISHED_SKILL_SNAPSHOT_TABLE,
    PUBLISHED_SKILL_SOURCE_ID,
    SKILL_PUBLICATION_VERSION,
    PendingSkillSnapshotRow,
    PublishedSkillSnapshotRow,
    SkillSnapshotKey,
)
from .sources import (
    PublishedSkillSnapshot,
    SkillImportBaseline,
    SkillImportCandidate,
    SkillImportConflict,
    SkillImportPreview,
    SkillSourceState,
    UnpublishedSkillSource,
)

_STORAGE_ERRORS = (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)


class _PublicationVersion(Model):
    publication_version: PositiveInt


async def discard_pending_skill_snapshot(
    session: DatabaseSession, source_id: str
) -> None:
    await session.delete(
        PENDING_SKILL_SNAPSHOT_TABLE,
        DeleteQuery(Equals(PENDING_SKILL_SOURCE_ID, source_id)),
    )


async def discard_skill_snapshots(session: DatabaseSession, source_id: str) -> None:
    await discard_pending_skill_snapshot(session, source_id)
    await session.delete(
        PUBLISHED_SKILL_SNAPSHOT_TABLE,
        DeleteQuery(Equals(PUBLISHED_SKILL_SOURCE_ID, source_id)),
    )


async def _read_source(session: ReadSession, source_id: str) -> SkillSourceRow | None:
    return await session.find_one(
        SKILL_SOURCE_TABLE,
        Query(Equals(SKILL_SOURCE_ID, source_id), AllFields(), Unordered()),
    )


async def _read_baseline(
    session: ReadSession, source_id: str
) -> SkillImportBaseline | None:
    source = await _read_source(session, source_id)
    if source is None:
        return None
    return await source_baseline(session, source)


async def source_baseline(session: ReadSession, source: SkillSourceRow) -> SkillImportBaseline:
    source_id = source.id
    published = await session.find_one(
        PUBLISHED_SKILL_SNAPSHOT_TABLE,
        Query(
            Equals(PUBLISHED_SKILL_SOURCE_ID, source_id),
            Fields(
                _PublicationVersion,
                (
                    cast(
                        Field[PublishedSkillSnapshotRow, object],
                        SKILL_PUBLICATION_VERSION,
                    ),
                ),
            ),
            Unordered(),
        ),
    )
    return SkillImportBaseline(
        source_id=source_id,
        configuration_version=source.configuration_version,
        publication_version=0 if published is None else published.publication_version,
    )


def _publication(row: PublishedSkillSnapshotRow) -> PublishedSkillSnapshot:
    return PublishedSkillSnapshot(
        source_id=row.source_id,
        configuration_version=row.configuration_version,
        publication_version=row.publication_version,
        snapshot=row.snapshot,
    )


async def read_skill_source_state(
    session: ReadSession, source_id: str
) -> SkillSourceState | None:
    source = await _read_source(session, source_id)
    if source is None:
        return None
    published = await session.find_one(
        PUBLISHED_SKILL_SNAPSHOT_TABLE,
        Query(Equals(PUBLISHED_SKILL_SOURCE_ID, source_id), AllFields(), Unordered()),
    )
    return SkillSourceState(
        baseline=SkillImportBaseline(
            source_id=source.id,
            configuration_version=source.configuration_version,
            publication_version=0
            if published is None
            else published.publication_version,
        ),
        source=source.definition.root.config,
        published=UnpublishedSkillSource()
        if published is None
        else _publication(published),
    )


async def _read_current_pending(
    session: ReadSession, source_id: str, candidate_id: str
) -> PendingSkillSnapshotRow | None:
    pending = await session.find_one(
        PENDING_SKILL_SNAPSHOT_TABLE,
        Query(
            AllOf(
                (
                    Equals(PENDING_SKILL_SOURCE_ID, source_id),
                    Equals(PENDING_SKILL_CANDIDATE_ID, candidate_id),
                )
            ),
            AllFields(),
            Unordered(),
        ),
    )
    if pending is None:
        return None
    baseline = SkillImportBaseline(
        source_id=source_id,
        configuration_version=pending.configuration_version,
        publication_version=pending.publication_version,
    )
    return pending if await _read_baseline(session, source_id) == baseline else None


class DatabaseSkillSnapshotStore:
    def __init__(self, database: Database, *, registry: GrantTargetRegistry) -> None:
        self._database = database
        self._registry = registry

    async def read_source_state(
        self, source_id: str
    ) -> SkillSourceState | SkillImportConflict | None:
        try:
            async with self._database.read_session() as session:
                return await read_skill_source_state(session, source_id)
        except _STORAGE_ERRORS:
            return SkillImportConflict.STORAGE_UNAVAILABLE

    async def stage_candidate_if_current(
        self, candidate: SkillImportCandidate
    ) -> SkillImportPreview | SkillImportConflict:
        baseline = candidate.baseline
        candidate_id = str(uuid4())
        row = PendingSkillSnapshotRow(
            source_id=baseline.source_id,
            candidate_id=candidate_id,
            configuration_version=baseline.configuration_version,
            publication_version=baseline.publication_version,
            snapshot=candidate.snapshot,
        )
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                if await _read_baseline(session, row.source_id) != baseline:
                    return SkillImportConflict.STALE_PREVIEW
                await session.upsert(
                    PENDING_SKILL_SNAPSHOT_TABLE,
                    UpsertCommand(
                        key=SkillSnapshotKey(source_id=row.source_id), row=row
                    ),
                )
        except _STORAGE_ERRORS:
            return SkillImportConflict.STORAGE_UNAVAILABLE
        return candidate.preview(candidate_id)

    async def approve_candidate(
        self, source_id: str, candidate_id: str
    ) -> PublishedSkillSnapshot | SkillImportConflict:
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                pending = await _read_current_pending(session, source_id, candidate_id)
                if pending is None:
                    return SkillImportConflict.CANDIDATE_NOT_PENDING
                row = PublishedSkillSnapshotRow(
                    source_id=source_id,
                    configuration_version=pending.configuration_version,
                    publication_version=pending.publication_version + 1,
                    snapshot=pending.snapshot,
                )
                await session.upsert(
                    PUBLISHED_SKILL_SNAPSHOT_TABLE,
                    UpsertCommand(key=SkillSnapshotKey(source_id=source_id), row=row),
                )
                await prune_skill_grants(
                    session,
                    source_id,
                    frozenset(skill.name for skill in row.snapshot.skills),
                    registry=self._registry,
                )
                await discard_pending_skill_snapshot(session, source_id)
        except _STORAGE_ERRORS:
            return SkillImportConflict.STORAGE_UNAVAILABLE
        return _publication(row)
