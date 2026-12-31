from collections import defaultdict
from itertools import batched
from typing import Protocol
from uuid import UUID

from pydantic import ConfigDict

from umbod.core.callers import CallerSnapshot, GroupMembership
from umbod.core.group_grants import GrantTarget, GroupGrantTarget
from umbod.core.group_grants.authorization import authorize_in_session, ensure_unexpired
from umbod.core.group_grants.gates import domain_enabled
from umbod.core.group_grants.registry import (
    GrantTargetRegistry,
    ManagedCredential,
)
from umbod.core.group_grants.sources import resolve_caller_sources
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import (
    AllFields,
    Database,
    OneOf,
    Query,
    ReadSession,
    Unordered,
)
from umbod.proxies import Model

from .grant_reader import read_skill_refs
from .models import Skill, SkillName
from .snapshot_schema import PUBLISHED_SKILL_SNAPSHOT_TABLE, PUBLISHED_SKILL_SOURCE_ID


class AuthorizedPublishedSkill(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: UUID
    skill: Skill


class PublishedSkillReader(Protocol):
    async def list_for_caller(
        self, caller: CallerSnapshot
    ) -> tuple[AuthorizedPublishedSkill, ...]: ...

    async def list_for_credential(
        self, credential: ManagedCredential
    ) -> tuple[AuthorizedPublishedSkill, ...]: ...


async def _approved_skills(
    session: ReadSession,
    targets: tuple[GrantTarget, ...],
    *,
    registry: GrantTargetRegistry,
) -> tuple[AuthorizedPublishedSkill, ...]:
    names_by_source: dict[str, set[SkillName]] = defaultdict(set)
    for target in targets:
        for ref in await read_skill_refs(session, target, registry=registry):
            names_by_source[str(ref.source_id)].add(ref.name)
    authorized: list[AuthorizedPublishedSkill] = []
    for source_ids in batched(sorted(names_by_source), 200):
        publications = await session.find_many(
            PUBLISHED_SKILL_SNAPSHOT_TABLE,
            Query(
                OneOf(PUBLISHED_SKILL_SOURCE_ID, source_ids), AllFields(), Unordered()
            ),
        )
        authorized.extend(
            AuthorizedPublishedSkill(source_id=UUID(row.source_id), skill=skill)
            for row in publications
            for skill in row.snapshot.skills
            if skill.name in names_by_source[row.source_id]
        )
    return tuple(sorted(authorized, key=lambda item: (item.source_id, item.skill.name)))


class DatabasePublishedSkillReader(PublishedSkillReader):
    def __init__(
        self, database: Database, *, registry: GrantTargetRegistry
    ) -> None:
        self._database = database
        self._registry = registry

    async def list_for_caller(
        self, caller: CallerSnapshot
    ) -> tuple[AuthorizedPublishedSkill, ...]:
        async with self._database.read_session() as session:
            sources = await resolve_caller_sources(session, caller, registry=self._registry)
            if sources is None:
                return await self._for_groups(session, caller.groups)
            return await _approved_skills(session, sources.all_targets, registry=self._registry)

    async def _for_groups(
        self, session: ReadSession, groups: GroupMembership
    ) -> tuple[AuthorizedPublishedSkill, ...]:
        targets: list[GrantTarget] = []
        for group_id in dict.fromkeys(groups.group_ids):
            group = await read_group_instance(session, group_id)
            if group is not None:
                targets.append(GroupGrantTarget(kind="group", instance_id=group.instance_id))
        return await _approved_skills(session, tuple(targets), registry=self._registry)

    async def list_for_credential(
        self, credential: ManagedCredential
    ) -> tuple[AuthorizedPublishedSkill, ...]:
        async with self._database.read_session() as session:
            context = await authorize_in_session(session, credential, registry=self._registry)
            sources = context.sources
            for inherited in sources.inherited_targets:
                self._registry.require(inherited, "skills")
            enabled = await domain_enabled(session, sources.direct_target, "skills", registry=self._registry)
            approved = await _approved_skills(session, sources.all_targets if enabled else (), registry=self._registry)
        ensure_unexpired(context)
        return approved
