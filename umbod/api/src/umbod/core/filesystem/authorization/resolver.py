from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial

from pydantic import Field

from umbod.core.group_grants.registry import (
    DEFAULT_TARGET_REGISTRY, GrantTargetNotFound, GrantTargetRegistry, StaleGrantSources,
)
from umbod.core.group_grants.sources import resolve_caller_sources
from umbod.core.persistence import PersistenceDecodingError, ReadSession
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerSnapshot,
    DeclaredIssuer,
    SubjectIdentity,
)

from ..errors import PolicyUnavailable
from ..models import Permission, Principal, PrincipalType
from ..namespaces.models import NamespacePolicy, SharedNamespaceGrant, SharedNamespaceResource, namespace_permissions_for_access
from .errors import PermissionDenied
from .models import ResolvedIdentity, UnresolvedIdentity


class _NamespaceIdentity(ResolvedIdentity):
    direct: frozenset[SharedNamespaceGrant] = Field(exclude=True)

    def namespace_permissions(self, policy: NamespacePolicy) -> frozenset[Permission]:
        baseline = super().namespace_permissions(policy)
        if policy.kind != "shared" or policy.issuer != self.user.issuer:
            return baseline
        resource = SharedNamespaceResource.from_policy(policy)
        for grant in self.direct:
            if grant.resource == resource:
                return baseline | namespace_permissions_for_access(grant.action)
        return baseline


class _VerifiedCaller(ResolvedIdentity):
    lookup: Callable[[ReadSession], Awaitable[frozenset[SharedNamespaceGrant]]] = Field(exclude=True, repr=False)

    async def in_session(self, session: ReadSession) -> ResolvedIdentity:
        direct = await self.lookup(session)
        return _NamespaceIdentity(user=self.user, groups=self.groups, direct=direct)


@dataclass(frozen=True, kw_only=True)
class VerifiedIdentityResolver:
    registry: GrantTargetRegistry = DEFAULT_TARGET_REGISTRY

    async def _direct(
        self, caller: CallerSnapshot, issuer: str, session: ReadSession,
    ) -> frozenset[SharedNamespaceGrant]:
        from ..target_grants import direct_namespace_grants

        try:
            sources = await resolve_caller_sources(session, caller, registry=self.registry)
            if sources is None:
                return frozenset()
            return await direct_namespace_grants(session, sources, issuer, registry=self.registry)
        except (GrantTargetNotFound, StaleGrantSources, PolicyUnavailable, PersistenceDecodingError, ValueError):
            raise PermissionDenied() from None

    async def resolve(self, caller: CallerSnapshot) -> ResolvedIdentity | UnresolvedIdentity:
        if not isinstance(caller, CallerSnapshot):
            return UnresolvedIdentity()
        context = caller.caller
        subject = context.subject
        if (
            context.authentication != AuthenticationProvenance.UPSTREAM_VERIFIED
            or not isinstance(subject, SubjectIdentity)
            or not isinstance(subject.issuer, DeclaredIssuer)
            or not subject.issuer.value.strip()
            or not subject.subject.strip()
            or any(not group.strip() for group in caller.groups.group_ids)
        ):
            return UnresolvedIdentity()
        issuer = subject.issuer.value
        identity = ResolvedIdentity(
            user=Principal(type=PrincipalType.USER, issuer=issuer, id=subject.subject),
            groups=frozenset(
                Principal(type=PrincipalType.GROUP, issuer=issuer, id=group)
                for group in caller.groups.group_ids
            ),
        )
        if not caller.direct_grants_allowed:
            return identity
        return _VerifiedCaller(
            user=identity.user, groups=identity.groups, lookup=partial(self._direct, caller, issuer),
        )
