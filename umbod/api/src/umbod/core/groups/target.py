from umbod.core.group_grants.contracts import (
    GrantSources, GrantTargetNotFound, IdentityRegistration, TargetPolicy, TargetRegistration,
)
from umbod.core.group_grants.models import GrantTarget
from umbod.core.persistence import ReadSession


async def _resolve(session: ReadSession, target: GrantTarget) -> GrantSources:
    from .stores.reads import read_group_by_instance_id

    group = await read_group_by_instance_id(session, target.target_id)
    if group is None:
        raise GrantTargetNotFound
    return GrantSources(target, (), group)


GROUP_IDENTITY = IdentityRegistration(
    target=TargetRegistration(
        kind="group",
        policy=TargetPolicy(
            administration="group_instance",
            domains=frozenset({"connectors", "skills", "filesystem", "tool_exposure"}),
            opt_in=frozenset(),
        ),
        resolve=_resolve,
        verify=None,
        directory=None,
    ),
    bearer=None,
)
