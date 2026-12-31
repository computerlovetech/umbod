from uuid import UUID

from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.group_grants.store import DatabaseGrantReader, DatabaseGrantStore
from umbod.core.persistence import DatabaseSession, PersistenceOperationError, ReadSession

from .grant_reader import SkillGrant
from .models import SkillName


async def source_grants(
    session: ReadSession, source_id: UUID, *, registry: GrantTargetRegistry
) -> tuple[SkillGrant, ...]:
    reader = DatabaseGrantReader(session, "skill", SkillGrant, registry=registry)
    return await reader.list_for_scope(str(source_id))


async def discard_reviewed_grants(
    session: DatabaseSession,
    source_id: UUID,
    expected_count: int,
    *, registry: GrantTargetRegistry,
) -> None:
    store = DatabaseGrantStore(session, "skill", SkillGrant, registry=registry)
    if await store.revoke_scope(str(source_id)) != expected_count:
        raise PersistenceOperationError("Skill grant count changed during deletion")


async def prune_skill_grants(
    session: DatabaseSession,
    source_id: str,
    retained_names: frozenset[SkillName],
    *, registry: GrantTargetRegistry,
) -> None:
    scope = str(UUID(source_id))
    store = DatabaseGrantStore(session, "skill", SkillGrant, registry=registry)
    grants = await store.list_for_scope(scope)
    obsolete = tuple(
        grant.resource for grant in grants if grant.resource.name not in retained_names
    )
    removed = (
        await store.revoke_resources(scope, set(obsolete))
        if retained_names
        else await store.revoke_scope(scope)
    )
    if removed != len(obsolete):
        raise PersistenceOperationError("Skill grant count changed during pruning")
