from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)

from .ports import ObservedUserDirectory
from .user_models import (
    ObservedUserNotFound,
    ObservedUserProfile,
    ScopedUserSearch,
    SubjectUsersLookup,
    UserLookup,
    UserSearchDenied,
    UserSearchPage,
    UserSearchQuery,
)


def verified_subject(caller: CallerContext, issuer: str) -> str:
    subject = caller.subject
    if (
        caller.authentication == AuthenticationProvenance.UPSTREAM_VERIFIED
        and isinstance(subject, SubjectIdentity)
        and isinstance(subject.issuer, DeclaredIssuer)
        and issuer.strip()
        and subject.issuer.value == issuer
        and subject.subject.strip()
    ):
        return subject.subject
    return ""


class ObservedUserService:
    def __init__(self, directory: ObservedUserDirectory, issuer: str) -> None:
        self._directory = directory
        self._issuer = issuer

    def _is_authorized(self, caller: CallerContext) -> bool:
        return bool(verified_subject(caller, self._issuer))

    async def search(
        self, caller: CallerContext, query: UserSearchQuery
    ) -> UserSearchPage | UserSearchDenied:
        if not self._is_authorized(caller):
            return UserSearchDenied()
        return await self._directory.search_user_names(
            ScopedUserSearch(
                issuer=self._issuer,
                query=query.query,
                limit=query.limit,
                excluded_subjects=query.excluded_subjects,
            )
        )

    async def profiles(
        self, caller: CallerContext, subjects: frozenset[str],
    ) -> tuple[ObservedUserProfile, ...] | UserSearchDenied:
        if not self._is_authorized(caller):
            return UserSearchDenied()
        return await self._directory.find_subject_users(
            SubjectUsersLookup(issuer=self._issuer, subjects=subjects),
        )

    async def resolve(
        self, caller: CallerContext, user_id: str,
    ) -> SubjectIdentity | ObservedUserNotFound | UserSearchDenied:
        if not self._is_authorized(caller):
            return UserSearchDenied()
        lookup = UserLookup(issuer=self._issuer, user_id=user_id)
        identity = await self._directory.find_user_identity(lookup)
        if (
            identity is None
            or identity.issuer != self._issuer
            or identity.user_id != user_id
        ):
            return ObservedUserNotFound()
        return SubjectIdentity(
            issuer=DeclaredIssuer(value=identity.issuer),
            subject=identity.subject,
        )
