from dataclasses import dataclass
from typing import Literal

from umbod.core.group_grants import GrantAddition, GrantTarget, GroupGrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.group_grants.sources import GrantTargetNotFound
from umbod.core.group_grants.store import DatabaseGrantStore
from umbod.core.groups.models import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    TransactionMode,
)

from .grant_catalogue_store import read_published_catalogue
from .grant_reader import SkillGrant, ordered_refs, read_skill_refs
from .grants import SkillGrantFailure, SkillGrantService, SkillRef
from .snapshot_schema import PUBLISHED_SKILL_SOURCE_ID


_STORAGE_ERRORS = (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)


@dataclass(frozen=True, slots=True)
class SkillGrantDelta:
    additions: frozenset[SkillRef]
    removals: frozenset[SkillRef]

    async def apply(
        self,
        session: DatabaseSession,
        target: GrantTarget,
        *,
        registry: GrantTargetRegistry,
    ) -> None:
        registry.require(target, "skills")
        store = DatabaseGrantStore(session, "skill", SkillGrant, registry=registry)
        additions = tuple(
            SkillGrant(target=target, resource=ref.as_resource(), action="use")
            for ref in ordered_refs(self.additions)
        )
        if (
            additions
            and await store.add_many(additions) is GrantAddition.TARGET_NOT_FOUND
        ):
            raise GrantTargetNotFound()
        for ref in ordered_refs(self.removals):
            await store.revoke(
                SkillGrant(target=target, resource=ref.as_resource(), action="use")
            )


class DatabaseSkillGrantService(SkillGrantService):
    def __init__(self, database: Database, *, registry: GrantTargetRegistry) -> None:
        self._database = database
        self._registry = registry

    async def grant(
        self, group: GroupInstance, skill: SkillRef
    ) -> Literal[True] | SkillGrantFailure:
        return await self._change(group, skill, grant=True)

    async def revoke(
        self, group: GroupInstance, skill: SkillRef
    ) -> Literal[True] | SkillGrantFailure:
        return await self._change(group, skill, grant=False)

    async def _change(
        self, group: GroupInstance, skill: SkillRef, *, grant: bool
    ) -> Literal[True] | SkillGrantFailure:
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                if await read_group_instance(session, group.group_id) != group:
                    return SkillGrantFailure.GROUP_NOT_FOUND
                target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
                requested = frozenset({skill})
                if grant:
                    catalogue = await read_published_catalogue(
                        session, Equals(PUBLISHED_SKILL_SOURCE_ID, str(skill.source_id))
                    )
                    valid = catalogue.validate_additions(requested)
                    if valid is SkillGrantFailure.PUBLICATION_NOT_CURRENT:
                        existing = await read_skill_refs(
                            session, target, registry=self._registry
                        )
                        if skill in existing:
                            return True
                    if valid is not True:
                        return valid
                    delta = SkillGrantDelta(requested, frozenset())
                else:
                    delta = SkillGrantDelta(frozenset(), requested)
                await delta.apply(session, target, registry=self._registry)
        except GrantTargetNotFound:
            return SkillGrantFailure.GROUP_NOT_FOUND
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
                target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
                return await read_skill_refs(session, target, registry=self._registry)
        except GrantTargetNotFound:
            return SkillGrantFailure.GROUP_NOT_FOUND
        except _STORAGE_ERRORS:
            return SkillGrantFailure.STORAGE_UNAVAILABLE
