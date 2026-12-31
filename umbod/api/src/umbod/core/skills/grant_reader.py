from collections.abc import Iterable

from umbod.core.group_grants import Grant, GrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.group_grants.store import DatabaseGrantReader
from umbod.core.persistence import ReadSession

from .grants import SkillAction, SkillRef, SkillResource


SkillGrant = Grant[SkillResource, SkillAction]


def ordered_refs(refs: Iterable[SkillRef]) -> tuple[SkillRef, ...]:
    return tuple(sorted(refs, key=lambda ref: (ref.source_id, ref.name)))


async def read_skill_refs(
    session: ReadSession, target: GrantTarget, *, registry: GrantTargetRegistry
) -> tuple[SkillRef, ...]:
    grants = await read_skill_grants(session, target, registry=registry)
    return tuple(grant.resource.reference() for grant in grants)


async def read_skill_grants(
    session: ReadSession, target: GrantTarget, *, registry: GrantTargetRegistry
) -> tuple[SkillGrant, ...]:
    registry.require(target, "skills")
    reader = DatabaseGrantReader(session, "skill", SkillGrant, registry=registry)
    grants = await reader.list_for_target(target)
    return tuple(
        sorted(
            grants, key=lambda grant: (grant.resource.source_id, grant.resource.name)
        )
    )
