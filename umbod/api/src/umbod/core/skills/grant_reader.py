from collections.abc import Awaitable, Callable
from functools import partial
from uuid import UUID

from umbod.core.group_grants import GroupGrant, GroupGrantReader
from umbod.core.groups.models import GroupInstance, GroupInstanceId
from umbod.core.groups.stores.reads import group_instance_exists, read_group_instance
from umbod.core.persistence import AllFields, Equals, Query, ReadSession, Unordered

from .grant_schema import GRANT_GROUP_INSTANCE_ID, SKILL_GROUP_GRANT_TABLE
from .grants import SkillAction, SkillResource


SkillGroupGrant = GroupGrant[SkillResource, SkillAction]
type SkillGroupGrantReader = GroupGrantReader[SkillResource, SkillAction]
type GroupInstanceCheck = Callable[[GroupInstanceId], Awaitable[bool]]


def create_skill_group_grant_reader(session: ReadSession) -> SkillGroupGrantReader:
    return _LegacySkillGroupGrantReader(
        session, partial(group_instance_exists, session)
    )


async def resolve_skill_group_grant_reader(
    session: ReadSession, group_id: str
) -> tuple[GroupInstance, SkillGroupGrantReader] | None:
    group = await read_group_instance(session, group_id)
    if group is None:
        return None
    resolved_instance_id = group.instance_id

    async def matches_resolved_group(instance_id: GroupInstanceId) -> bool:
        return instance_id == resolved_instance_id

    return group, _LegacySkillGroupGrantReader(session, matches_resolved_group)


class _LegacySkillGroupGrantReader(GroupGrantReader[SkillResource, SkillAction]):
    def __init__(
        self, session: ReadSession, instance_exists: GroupInstanceCheck
    ) -> None:
        self._session = session
        self._instance_exists = instance_exists

    async def list_for_group(
        self, instance_id: GroupInstanceId
    ) -> tuple[SkillGroupGrant, ...]:
        if not await self._instance_exists(instance_id):
            return ()
        rows = await self._session.find_many(
            SKILL_GROUP_GRANT_TABLE,
            Query(
                Equals(GRANT_GROUP_INSTANCE_ID, instance_id), AllFields(), Unordered()
            ),
        )
        return tuple(
            SkillGroupGrant(
                group_instance_id=row.group_instance_id,
                resource=SkillResource(
                    kind="skill", source_id=UUID(row.source_id), name=row.skill_name
                ),
                action="use",
            )
            for row in sorted(rows, key=lambda row: (row.source_id, row.skill_name))
        )
