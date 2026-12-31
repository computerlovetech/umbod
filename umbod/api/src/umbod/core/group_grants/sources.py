from umbod.core.callers import CallerSnapshot
from umbod.core.groups.models import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.groups.stores.schema import GROUP_ID, GROUP_INSTANCE_PROJECTION, GROUP_TABLE
from umbod.core.identity.user_target import resolve_user_target
from umbod.core.persistence import OneOf, Query, ReadSession, Unordered

from .models import GrantTarget, validate_grant_target
from .registry import (
    GrantSources,
    GrantTargetNotFound,
    GrantTargetRegistry,
    StaleGrantSources,
    uses_group_instance_lookup,
)


__all__ = [
    "GrantSources",
    "GrantTargetNotFound",
    "StaleGrantSources",
    "resolve_caller_sources",
    "resolve_grant_sources",
]


def _instances(target: GrantTarget, sources: GrantSources) -> tuple[GroupInstance, ...]:
    if sources.target != target or not isinstance(sources.groups, tuple):
        raise StaleGrantSources
    if target.kind == "group":
        group = sources.direct_group
        if not isinstance(group, GroupInstance) or group.instance_id != target.target_id or sources.groups:
            raise StaleGrantSources
        return (group,)
    if sources.direct_group is not None:
        raise StaleGrantSources
    return sources.groups


async def resolve_caller_sources(
    session: ReadSession, caller: CallerSnapshot, *, registry: GrantTargetRegistry,
) -> GrantSources | None:
    target = await resolve_user_target(session, caller, registry=registry)
    if target is None:
        return None
    group_ids = frozenset(caller.groups.group_ids)
    if not group_ids:
        return GrantSources(target, ())
    groups = await session.find_many(
        GROUP_TABLE, Query(OneOf(GROUP_ID, tuple(group_ids)), GROUP_INSTANCE_PROJECTION, Unordered()),
    )
    if (
        not all(group.group_id in group_ids for group in groups)
        or len({group.instance_id for group in groups}) != len(groups)
        or len({group.group_id for group in groups}) != len(groups)
    ):
        raise StaleGrantSources
    return GrantSources(target, tuple(sorted(groups, key=lambda group: group.group_id)))


async def resolve_grant_sources(
    session: ReadSession,
    target: GrantTarget,
    *, registry: GrantTargetRegistry,
) -> GrantSources:
    target = validate_grant_target(target)
    registration = registry.adapter(target)
    sources = await registration.resolve(session, target)
    if uses_group_instance_lookup(registration):
        _instances(target, sources)
    else:
        await validate_sources(session, target, sources)
    return sources


async def validate_sources(session: ReadSession, target: GrantTarget, sources: GrantSources) -> None:
    seen: set[str] = set()
    for group in _instances(target, sources):
        if (
            not isinstance(group, GroupInstance)
            or group.instance_id in seen
            or await read_group_instance(session, group.group_id) != group
        ):
            raise StaleGrantSources
        seen.add(group.instance_id)
