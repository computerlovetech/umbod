from collections import defaultdict
from itertools import batched
from typing import Protocol
from uuid import UUID

from pydantic import ConfigDict

from umbod.core.callers import GroupMembership
from umbod.core.persistence import (
    AllFields,
    Database,
    OneOf,
    Query,
    ReadSession,
    Unordered,
)
from umbod.proxies import Model

from .grant_reader import resolve_skill_group_grant_reader
from .models import Skill, SkillName
from .snapshot_schema import PUBLISHED_SKILL_SNAPSHOT_TABLE, PUBLISHED_SKILL_SOURCE_ID


class AuthorizedPublishedSkill(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: UUID
    skill: Skill


class PublishedSkillReader(Protocol):
    async def list_for_groups(
        self, groups: GroupMembership
    ) -> tuple[AuthorizedPublishedSkill, ...]: ...


async def _granted_skill_names(
    session: ReadSession, groups: GroupMembership
) -> dict[str, set[SkillName]]:
    names_by_source: dict[str, set[SkillName]] = defaultdict(set)
    for group_id in dict.fromkeys(groups.group_ids):
        resolved = await resolve_skill_group_grant_reader(session, group_id)
        if resolved is None:
            continue
        group, reader = resolved
        for grant in await reader.list_for_group(group.instance_id):
            if grant.action == "use":
                names_by_source[str(grant.resource.source_id)].add(grant.resource.name)
    return names_by_source


class DatabasePublishedSkillReader(PublishedSkillReader):
    def __init__(self, database: Database) -> None:
        self._database = database

    async def list_for_groups(
        self, groups: GroupMembership
    ) -> tuple[AuthorizedPublishedSkill, ...]:
        if not groups.group_ids:
            return ()
        authorized: list[AuthorizedPublishedSkill] = []
        async with self._database.read_session() as session:
            names_by_source = await _granted_skill_names(session, groups)
            for source_ids in batched(sorted(names_by_source), 200):
                publications = await session.find_many(
                    PUBLISHED_SKILL_SNAPSHOT_TABLE,
                    Query(
                        OneOf(PUBLISHED_SKILL_SOURCE_ID, source_ids),
                        AllFields(),
                        Unordered(),
                    ),
                )
                authorized.extend(
                    AuthorizedPublishedSkill(source_id=UUID(row.source_id), skill=skill)
                    for row in publications
                    for skill in row.snapshot.skills
                    if skill.name in names_by_source[row.source_id]
                )
        return tuple(
            sorted(authorized, key=lambda item: (item.source_id, item.skill.name))
        )
