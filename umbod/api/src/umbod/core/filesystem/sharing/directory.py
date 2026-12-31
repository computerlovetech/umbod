from collections.abc import Callable
from dataclasses import dataclass

from umbod.core.callers import CallerSnapshot
from umbod.core.group_grants.contracts import (
    DirectoryEntry, GrantTargetNotFound, GrantTargetRegistry, StaleGrantSources, TargetDirectory,
)
from umbod.core.group_grants.models import GrantTarget, validate_grant_target
from umbod.core.group_grants.sources import resolve_grant_sources
from umbod.core.identity_directory.ports import ObservedUserDirectory
from umbod.core.identity_directory.user_models import (
    ObservedUserNotFound, ObservedUserProfile, ScopedUserSearch, SubjectUsersLookup,
    UserLookup, UserSearchDenied, UserSearchPage, UserSearchQuery,
)
from umbod.core.identity_directory.users import ObservedUserService
from umbod.core.persistence import ReadSession

from ..authorization import ObservedUserPrincipalResolver, PermissionDenied
from ..authorization.managed import ManagedNamespaceIdentity
from ..models import Principal, PrincipalType

from .errors import InvalidSharingPolicy, SharingPolicyUnavailable


@dataclass(frozen=True, slots=True)
class SharingUsers:
    directory: ObservedUserDirectory
    issuer: str
    authority: CallerSnapshot | ManagedNamespaceIdentity

    async def search(self, query: UserSearchQuery) -> UserSearchPage:
        if isinstance(self.authority, ManagedNamespaceIdentity):
            self.authority.require_active()
            return await self.directory.search_user_names(ScopedUserSearch(
                issuer=self.issuer, query=query.query, limit=query.limit, excluded_subjects=query.excluded_subjects,
            ))
        users = await ObservedUserService(self.directory, self.issuer).search(self.authority.caller, query)
        if isinstance(users, UserSearchDenied):
            raise PermissionDenied()
        return users

    async def labels(
        self, subjects: frozenset[str], required: bool,
    ) -> tuple[ObservedUserProfile, ...]:
        if not subjects and not required:
            return ()
        if isinstance(self.authority, ManagedNamespaceIdentity):
            self.authority.require_active()
            return await self.directory.find_subject_users(SubjectUsersLookup(issuer=self.issuer, subjects=subjects))
        profiles = await ObservedUserService(self.directory, self.issuer).profiles(self.authority.caller, subjects)
        if isinstance(profiles, UserSearchDenied):
            if required:
                raise PermissionDenied()
            return ()
        return profiles

    async def principal(self, user_id: str) -> Principal:
        if isinstance(self.authority, ManagedNamespaceIdentity):
            self.authority.require_active()
            user = await self.directory.find_user_identity(UserLookup(issuer=self.issuer, user_id=user_id))
            if user is None or user.issuer != self.issuer or user.user_id != user_id:
                raise InvalidSharingPolicy()
            return Principal(type=PrincipalType.USER, issuer=self.issuer, id=user.subject)
        users = ObservedUserService(self.directory, self.issuer)
        principal = await ObservedUserPrincipalResolver(users).resolve(self.authority.caller, user_id)
        if isinstance(principal, UserSearchDenied):
            raise PermissionDenied()
        if isinstance(principal, ObservedUserNotFound):
            raise InvalidSharingPolicy()
        return principal


def _validated(kind: str, entries: tuple[DirectoryEntry, ...]) -> tuple[DirectoryEntry, ...]:
    if not isinstance(entries, tuple):
        raise SharingPolicyUnavailable
    validated: dict[str, DirectoryEntry] = {}
    for entry in entries:
        if not isinstance(entry, DirectoryEntry) or not isinstance(entry.target, GrantTarget):
            raise SharingPolicyUnavailable
        target = validate_grant_target(entry.target)
        if target.kind != kind or target.target_id in validated:
            raise SharingPolicyUnavailable
        if not isinstance(entry.label, str) or not entry.label.strip() or not entry.label.isprintable():
            raise SharingPolicyUnavailable
        validated[target.target_id] = DirectoryEntry(target, entry.label)
    return tuple(validated.values())


@dataclass(frozen=True, slots=True)
class ManagedSharingDirectory:
    session: ReadSession
    registry: GrantTargetRegistry

    def _providers(self) -> dict[str, Callable[[ReadSession], TargetDirectory]]:
        return {
            adapter.kind: adapter.directory for adapter in self.registry.adapters
            if adapter.directory is not None
            and adapter.policy.administration == "replacement"
            and "filesystem" in adapter.policy.domains
        }

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(sorted(self._providers()))

    async def search(self, query: str, limit: int) -> tuple[DirectoryEntry, ...]:
        entries: list[DirectoryEntry] = []
        try:
            for kind, provider in self._providers().items():
                page = await provider(self.session).search(query, limit)
                if len(page) > limit:
                    raise SharingPolicyUnavailable
                entries.extend(_validated(kind, page))
            entries.sort(key=lambda e: (e.label.casefold(), e.target.kind, e.target.target_id))
        except Exception:
            raise SharingPolicyUnavailable from None
        return tuple(entries[:limit])

    async def lookup(self, targets: frozenset[GrantTarget]) -> tuple[DirectoryEntry, ...]:
        entries: list[DirectoryEntry] = []
        try:
            for kind, provider in self._providers().items():
                ids = frozenset(t.target_id for t in targets if t.kind == kind)
                if not ids:
                    continue
                matches = await provider(self.session).lookup(ids)
                entries.extend(_validated(kind, matches))
            if any(entry.target not in targets for entry in entries):
                raise SharingPolicyUnavailable
        except Exception:
            raise SharingPolicyUnavailable from None
        return tuple(entries)

    async def require(self, target: GrantTarget) -> None:
        try:
            self.registry.require_recipient(target, "filesystem")
        except (GrantTargetNotFound, ValueError):
            raise InvalidSharingPolicy from None
        if not await self.lookup(frozenset({target})):
            raise InvalidSharingPolicy
        try:
            await resolve_grant_sources(self.session, target, registry=self.registry)
        except (GrantTargetNotFound, StaleGrantSources):
            raise InvalidSharingPolicy from None
        except Exception:
            raise SharingPolicyUnavailable from None
