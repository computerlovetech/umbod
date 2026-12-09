from collections.abc import Awaitable, Callable
from functools import partial
from uuid import UUID

from umbod.core.group_grants import GroupGrant, GroupGrantReader
from umbod.core.groups.models import GroupInstance, GroupInstanceId
from umbod.core.groups.stores.reads import RegisteredGroupRead, bind_registered_group_read, group_instance_exists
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


def skill_grant_reader(group_read: RegisteredGroupRead) -> SkillGroupGrantReader:
    return _LegacySkillGroupGrantReader(group_read.session, group_read.contains_instance)


async def resolve_skill_group_grant_reader(
    session: ReadSession, group_id: str
) -> tuple[GroupInstance, SkillGroupGrantReader] | None:
    group_read = await bind_registered_group_read(session, group_id)
    if group_read is None:
        return None
    return group_read.group, skill_grant_reader(group_read)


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
