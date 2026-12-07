from umbod.core.callers import CallerContext, DeclaredIssuer
from umbod.core.identity_directory.ports import ObservedUserResolver
from umbod.core.identity_directory.user_models import ObservedUserNotFound, UserSearchDenied

from ..models import Principal, PrincipalType


class ObservedUserPrincipalResolver:
    def __init__(self, users: ObservedUserResolver) -> None:
        self._users = users

    async def resolve(
        self, caller: CallerContext, user_id: str,
    ) -> Principal | ObservedUserNotFound | UserSearchDenied:
        identity = await self._users.resolve(caller, user_id)
        if isinstance(identity, (ObservedUserNotFound, UserSearchDenied)):
            return identity
        if not isinstance(identity.issuer, DeclaredIssuer):
            return UserSearchDenied()
        return Principal(
            type=PrincipalType.USER, issuer=identity.issuer.value, id=identity.subject
        )
