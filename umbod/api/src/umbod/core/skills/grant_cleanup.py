from typing import cast

from umbod.core.persistence import (
    AllOf,
    DatabaseSession,
    DeleteQuery,
    Equals,
    Field,
    Fields,
    Query,
    Unordered,
)
from umbod.proxies import Model

from .grant_schema import (
    GRANT_SKILL_NAME,
    GRANT_SOURCE_ID,
    SKILL_GROUP_GRANT_TABLE,
    SkillGroupGrantRow,
)
from .models import SkillName


class _GrantedName(Model):
    skill_name: SkillName


_GRANTED_NAME = Fields(
    _GrantedName, (cast(Field[SkillGroupGrantRow, object], GRANT_SKILL_NAME),)
)


async def discard_skill_grants(session: DatabaseSession, source_id: str) -> None:
    await session.delete(
        SKILL_GROUP_GRANT_TABLE, DeleteQuery(Equals(GRANT_SOURCE_ID, source_id))
    )


async def prune_skill_grants(
    session: DatabaseSession, source_id: str, retained_names: frozenset[SkillName]
) -> None:
    if not retained_names:
        await discard_skill_grants(session, source_id)
        return
    source = Equals(GRANT_SOURCE_ID, source_id)
    rows = await session.find_many(
        SKILL_GROUP_GRANT_TABLE, Query(source, _GRANTED_NAME, Unordered())
    )
    obsolete_names = {row.skill_name for row in rows} - retained_names
    for name in sorted(obsolete_names):
        await session.delete(
            SKILL_GROUP_GRANT_TABLE,
            DeleteQuery(AllOf((source, Equals(GRANT_SKILL_NAME, name)))),
        )
