from dataclasses import dataclass

from umbod.core.callers import CallerContext, CallerSnapshot
from umbod.core.group_grants.contracts import (
    GrantSources,
    GrantTargetNotFound,
    GrantTargetRegistry,
    IdentityRegistration,
    StaleGrantSources,
    TargetPolicy,
    TargetRegistration,
)
from umbod.core.group_grants.models import GrantTarget
from umbod.core.identity_directory.models import valid_user_target_id
from umbod.core.identity_directory.store import SessionObservedUsers, read_observed_user
from umbod.core.identity_directory.user_models import ObservedUserProfile, UserLookup
from umbod.core.identity_directory.users import verified_subject
from umbod.core.persistence import ReadSession


async def find_observed_user(
    session: ReadSession, issuer: str, user_id: str,
) -> ObservedUserProfile | None:
    if not issuer.strip() or not valid_user_target_id(user_id):
        return None
    return await SessionObservedUsers(session).find_user_profile(UserLookup(issuer=issuer, user_id=user_id))


@dataclass(frozen=True, slots=True)
class _ObservedUserResolver:
    issuer: str

    async def __call__(self, session: ReadSession, target: GrantTarget) -> GrantSources:
        if target.kind != "user" or await find_observed_user(session, self.issuer, target.target_id) is None:
            raise GrantTargetNotFound
        return GrantSources(target, groups=())


def user_identity(issuer: str) -> IdentityRegistration:
    if not issuer.strip():
        raise ValueError("An upstream issuer is required")
    return IdentityRegistration(
        target=TargetRegistration(
            kind="user",
            policy=TargetPolicy(
                administration="replacement",
                domains=frozenset({"connectors", "skills", "filesystem", "tool_exposure"}),
                opt_in=frozenset(),
                node_share_control=False,
            ),
            resolve=_ObservedUserResolver(issuer),
            verify=None,
            directory=None,
        ),
        bearer=None,
    )


def user_target_issuer(registry: GrantTargetRegistry) -> str:
    for adapter in registry.adapters:
        if adapter.kind == "user" and isinstance(adapter.resolve, _ObservedUserResolver):
            return adapter.resolve.issuer
    return ""


def administrator_targets(
    caller: CallerContext, issuer: str, *, registry: GrantTargetRegistry, user_grants_enabled: bool,
) -> GrantTargetRegistry:
    if user_grants_enabled and verified_subject(caller, issuer) and user_target_issuer(registry) == issuer:
        return registry
    visible = tuple(adapter for adapter in registry.adapters if adapter.kind != "user")
    return registry if len(visible) == len(registry.adapters) else GrantTargetRegistry(visible)


async def resolve_user_target(
    session: ReadSession, caller: CallerSnapshot, *, registry: GrantTargetRegistry,
) -> GrantTarget | None:
    if not caller.direct_grants_allowed:
        return None
    issuer = user_target_issuer(registry)
    subject = verified_subject(caller.caller, issuer)
    if not subject:
        return None
    user = await read_observed_user(session, issuer, subject)
    if user is None:
        return None
    if not valid_user_target_id(user.user_id):
        raise StaleGrantSources
    return registry.target("user", user.user_id)
