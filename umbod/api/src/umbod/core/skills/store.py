from typing import Literal, cast
from uuid import UUID, uuid4

from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    Field,
    InsertCommand,
    NoFilter,
    OrderBy,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

from .configuration import (
    ConfiguredSkillSource,
    SkillSourceConfigurationFailure,
    SkillSourceDefinition,
    SkillSourceVersionConflict,
)
from .grant_cleanup import discard_skill_grants
from .schema import (
    SKILL_SOURCE_ID,
    SKILL_SOURCE_TABLE,
    SkillSourceKey,
    SkillSourceRow,
    StoredSkillSourceDefinition,
)
from .source_types import SOURCE_REGISTRY
from .snapshot_store import (
    discard_pending_skill_snapshot,
    discard_skill_snapshots,
)

_STORAGE_ERRORS = (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)


async def get_source_in_session(
    session: ReadSession, source_id: UUID
) -> SkillSourceRow | SkillSourceConfigurationFailure:
    row = await session.find_one(
        SKILL_SOURCE_TABLE,
        Query(Equals(SKILL_SOURCE_ID, str(source_id)), AllFields(), Unordered()),
    )
    if row is None:
        return SkillSourceConfigurationFailure.NOT_FOUND
    return row


def _configured(row: SkillSourceRow) -> ConfiguredSkillSource:
    return ConfiguredSkillSource(
        id=UUID(row.id),
        configuration_version=row.configuration_version,
        source=row.definition.root,
    )


async def create_source_in_session(
    session: DatabaseSession, source: SkillSourceDefinition
) -> ConfiguredSkillSource | SkillSourceConfigurationFailure:
    row = SkillSourceRow(
        id=str(uuid4()),
        configuration_version=1,
        definition=StoredSkillSourceDefinition(source),
    )
    if not await session.insert(SKILL_SOURCE_TABLE, InsertCommand(row=row)):
        return SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE
    return _configured(row)


async def replace_source_in_session(
    session: DatabaseSession, source_id: UUID, expected_version: int, source: SkillSourceDefinition
) -> ConfiguredSkillSource | SkillSourceConfigurationFailure | SkillSourceVersionConflict:
    row = await get_source_in_session(session, source_id)
    if isinstance(row, SkillSourceConfigurationFailure):
        return row
    if row.definition.root.type != source.type:
        return SkillSourceConfigurationFailure.TYPE_CHANGE
    if row.configuration_version != expected_version:
        return SkillSourceVersionConflict(
            current_configuration_version=row.configuration_version
        )
    if row.definition.root == source:
        return _configured(row)
    updated = SkillSourceRow(
        id=row.id,
        configuration_version=row.configuration_version + 1,
        definition=StoredSkillSourceDefinition(source),
    )
    await session.upsert(
        SKILL_SOURCE_TABLE,
        UpsertCommand(key=SkillSourceKey(id=row.id), row=updated),
    )
    if SOURCE_REGISTRY.invalidates_grants(row.definition.root, source):
        await discard_skill_grants(session, row.id)
    await discard_pending_skill_snapshot(session, row.id)
    return _configured(updated)


class DatabaseSkillSourceConfigurationStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def create(
        self, source: SkillSourceDefinition
    ) -> ConfiguredSkillSource | SkillSourceConfigurationFailure:
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                return await create_source_in_session(session, source)
        except _STORAGE_ERRORS:
            return SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE

    async def list_sources(
        self,
    ) -> tuple[ConfiguredSkillSource, ...] | SkillSourceConfigurationFailure:
        ordering = OrderBy((cast(Field[SkillSourceRow, object], SKILL_SOURCE_ID),))
        try:
            async with self._database.read_session() as session:
                rows = await session.find_many(
                    SKILL_SOURCE_TABLE, Query(NoFilter(), AllFields(), ordering)
                )
        except _STORAGE_ERRORS:
            return SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE
        return tuple(_configured(row) for row in rows)

    async def get(
        self, source_id: UUID
    ) -> ConfiguredSkillSource | SkillSourceConfigurationFailure:
        try:
            async with self._database.read_session() as session:
                row = await get_source_in_session(session, source_id)
        except _STORAGE_ERRORS:
            return SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE
        if isinstance(row, SkillSourceConfigurationFailure):
            return row
        return _configured(row)

    async def replace(
        self, source_id: UUID, expected_version: int, source: SkillSourceDefinition
    ) -> (
        ConfiguredSkillSource
        | SkillSourceConfigurationFailure
        | SkillSourceVersionConflict
    ):
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                return await replace_source_in_session(
                    session, source_id, expected_version, source
                )
        except _STORAGE_ERRORS:
            return SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE

    async def delete(
        self, source_id: UUID, expected_version: int
    ) -> Literal[True] | SkillSourceConfigurationFailure | SkillSourceVersionConflict:
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                row = await get_source_in_session(session, source_id)
                if isinstance(row, SkillSourceConfigurationFailure):
                    return row
                if row.configuration_version != expected_version:
                    return SkillSourceVersionConflict(
                        current_configuration_version=row.configuration_version
                    )
                await delete_source_in_session(session, row.id)
        except _STORAGE_ERRORS:
            return SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE
        return True


async def delete_source_in_session(session: DatabaseSession, source_id: str) -> None:
    await discard_skill_snapshots(session, source_id)
    await session.delete(SKILL_SOURCE_TABLE, DeleteQuery(Equals(cast(Field[SkillSourceRow, object], SKILL_SOURCE_ID), source_id)))
    await discard_skill_grants(session, source_id)
