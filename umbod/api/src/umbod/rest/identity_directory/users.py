from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from umbod.config import AppConfig
from umbod.core.callers import CallerContext
from umbod.core.group_grants.sources import GrantTargetNotFound
from umbod.core.identity import UuidHex
from umbod.core.identity.user_target import find_observed_user, user_target_issuer
from umbod.core.identity_directory import IdentityDirectoryStore
from umbod.core.identity_directory.models import DirectoryQuery, valid_user_ids
from umbod.core.identity_directory.user_models import UserSearchPage, UserSearchResult
from umbod.core.identity_directory.users import verified_subject
from umbod.core.persistence import PersistenceOperationError
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.dependencies import ReadyDatabaseDependency
from umbod.rest.identity_directory.deps import get_identity_directory
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.mcp_permissions.dependencies import AdministratorTargets
from umbod.rest.mcp_permissions.target_grant_policy import TargetGrantRoute

router = APIRouter(
    prefix="/users",
    route_class=TargetGrantRoute,
    responses={
        status: {
            "description": description,
            "headers": {"Cache-Control": {"schema": {"type": "string", "const": "no-store"}}},
        }
        for status, description in {
            200: "Observed user profiles",
            401: "Verified caller required",
            403: "Administrator access required",
            404: "User target not found",
            422: "Invalid request",
            500: "Request failed",
            503: "Directory unavailable",
        }.items()
    },
)


def require_user_target_issuer(
    registry: AdministratorTargets,
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    config: Annotated[AppConfig, Depends(get_app_config)],
) -> str:
    if not verified_subject(caller, config.oidc.issuer_url):
        raise HTTPException(status_code=401, detail="Unauthorized")
    issuer = user_target_issuer(registry)
    if not issuer:
        raise GrantTargetNotFound
    return issuer


UserTargetIssuer = Annotated[str, Depends(require_user_target_issuer)]


@router.get("")
async def search_users(
    issuer: UserTargetIssuer,
    search: Annotated[DirectoryQuery, Query()],
    store: Annotated[IdentityDirectoryStore, Depends(get_identity_directory)],
) -> UserSearchPage:
    page = await store.search_users(search.scoped(issuer=issuer, claim=""))
    if not valid_user_ids(page.users):
        raise PersistenceOperationError("Invalid observed user identifiers")
    return UserSearchPage(
        users=tuple(UserSearchResult(user_id=user.user_id, name=user.name) for user in page.users),
        has_more=page.has_more,
    )


@router.get("/{user_id}")
async def read_user(
    issuer: UserTargetIssuer, user_id: UuidHex, database: ReadyDatabaseDependency,
) -> UserSearchResult:
    async with database.read_session() as session:
        user = await find_observed_user(session, issuer, user_id)
    if user is None:
        raise GrantTargetNotFound
    return UserSearchResult(user_id=user.user_id, name=user.name)
