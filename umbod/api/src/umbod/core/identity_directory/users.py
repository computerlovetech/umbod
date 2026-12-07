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


class ObservedUserService:
    def __init__(self, directory: ObservedUserDirectory, issuer: str) -> None:
        self._directory = directory
        self._issuer = issuer

    def _is_authorized(self, caller: CallerContext) -> bool:
        subject = caller.subject
        return (
            caller.authentication == AuthenticationProvenance.UPSTREAM_VERIFIED
            and isinstance(subject, SubjectIdentity)
            and isinstance(subject.issuer, DeclaredIssuer)
            and bool(self._issuer.strip())
            and subject.issuer.value == self._issuer
            and bool(subject.subject.strip())
        )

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
