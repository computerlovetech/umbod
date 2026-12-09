from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from umbod.core.groups.models import GroupInstance, GroupInstanceId
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

from .grant_schema import (
    GRANT_GROUP_INSTANCE_ID,
    GRANT_SKILL_NAME,
    GRANT_SOURCE_ID,
    SKILL_GROUP_GRANT_TABLE,
    SkillGroupGrantRow,
)
from .grants import SkillGrantFailure, SkillGrantService, SkillRef
from .snapshot_store import read_skill_source_state
from .sources import PublishedSkillSnapshot


_STORAGE_ERRORS = (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)


def _grant_row(group: GroupInstance, skill: SkillRef) -> SkillGroupGrantRow:
    return SkillGroupGrantRow(
        source_id=str(skill.source_id),
        skill_name=skill.name,
        group_instance_id=group.instance_id,
    )


def _grant_key(row: SkillGroupGrantRow) -> AllOf[SkillGroupGrantRow]:
    return AllOf(
        (
            Equals(GRANT_SOURCE_ID, row.source_id),
            Equals(GRANT_SKILL_NAME, row.skill_name),
            Equals(GRANT_GROUP_INSTANCE_ID, row.group_instance_id),
        )
    )


async def _grant_published_skill(
    session: DatabaseSession, row: SkillGroupGrantRow
) -> Literal[True] | SkillGrantFailure:
    state = await read_skill_source_state(session, row.source_id)
    if state is None or not isinstance(state.published, PublishedSkillSnapshot):
        return SkillGrantFailure.SKILL_NOT_PUBLISHED
    if not any(
        skill.name == row.skill_name for skill in state.published.snapshot.skills
    ):
        return SkillGrantFailure.SKILL_NOT_PUBLISHED
    existing = await session.find_one(
        SKILL_GROUP_GRANT_TABLE, Query(_grant_key(row), AllFields(), Unordered())
    )
    if existing is not None:
        return True
    if state.published.configuration_version != state.baseline.configuration_version:
        return SkillGrantFailure.PUBLICATION_NOT_CURRENT
    await session.upsert(SKILL_GROUP_GRANT_TABLE, UpsertCommand(key=row, row=row))
    return True


async def read_skill_group_grants(
    session: ReadSession, instance_id: GroupInstanceId
) -> Sequence[SkillGroupGrantRow]:
    return await session.find_many(
        SKILL_GROUP_GRANT_TABLE,
        Query(Equals(GRANT_GROUP_INSTANCE_ID, instance_id), AllFields(), Unordered()),
    )


class DatabaseSkillGrantService(SkillGrantService):
    def __init__(self, database: Database) -> None:
        self._database = database

    async def grant(
        self, group: GroupInstance, skill: SkillRef
    ) -> Literal[True] | SkillGrantFailure:
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                if await read_group_instance(session, group.group_id) != group:
                    return SkillGrantFailure.GROUP_NOT_FOUND
                return await _grant_published_skill(session, _grant_row(group, skill))
        except _STORAGE_ERRORS:
            return SkillGrantFailure.STORAGE_UNAVAILABLE

    async def revoke(
        self, group: GroupInstance, skill: SkillRef
    ) -> Literal[True] | SkillGrantFailure:
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                if await read_group_instance(session, group.group_id) != group:
                    return SkillGrantFailure.GROUP_NOT_FOUND
                await session.delete(
                    SKILL_GROUP_GRANT_TABLE,
                    DeleteQuery(_grant_key(_grant_row(group, skill))),
                )
        except _STORAGE_ERRORS:
            return SkillGrantFailure.STORAGE_UNAVAILABLE
        return True

    async def list_for_group(
        self, group: GroupInstance
    ) -> tuple[SkillRef, ...] | SkillGrantFailure:
        try:
            async with self._database.read_session() as session:
                if await read_group_instance(session, group.group_id) != group:
                    return SkillGrantFailure.GROUP_NOT_FOUND
                rows = await read_skill_group_grants(session, group.instance_id)
        except _STORAGE_ERRORS:
            return SkillGrantFailure.STORAGE_UNAVAILABLE
        return tuple(
            SkillRef(source_id=UUID(row.source_id), name=row.skill_name)
            for row in sorted(rows, key=lambda row: (row.source_id, row.skill_name))
        )
