from typing import Annotated, Literal

from fastapi import Depends, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.core.filesystem.sharing import FilesystemSharing
from umbod.infrastructure import create_filesystem_sharing
from umbod.core.callers import CallerContext, CallerSnapshot, LegacyGroupClaimPolicy
from umbod.core.callers.groups import resolve_legacy_group_membership
from umbod.core.filesystem import ContentDriver, FilesystemCreation, Principal, PrincipalType
from umbod.core.filesystem.content import ContentService, FilesystemContent
from umbod.core.filesystem.content.grants import DownloadGrants
from umbod.core.filesystem.deletion import DeletionService, FilesystemDeletion
from umbod.core.filesystem.updates import NodeUpdateService, FilesystemNodeUpdates
from umbod.core.filesystem.authorization import (
    FilesystemIdentityResolver, LocalDevelopmentIdentityResolver, VerifiedIdentityResolver,
    PermissionDenied, UnresolvedIdentity,
)
from umbod.core.filesystem.authorization.binding import TransferAuthority
from umbod.core.filesystem.browsing import FilesystemBrowsing
from umbod.core.filesystem.browsing.exploration import FilesystemBrowser
from umbod.core.filesystem.models import NodeId
from umbod.core.filesystem.namespaces import NamespaceService
from umbod.infrastructure import create_filesystem_namespaces
from umbod.core.persistence import Database
from umbod.infrastructure import (
    create_filesystem_explorer, create_filesystem_browsing, create_filesystem_creation, create_filesystem_transactions,
    create_filesystem_uploads,
)
from umbod.rest.mcp_permissions.dependencies import TargetRegistryDependency
from umbod.rest.authentication.local import LOCAL_DEVELOPMENT_ISSUER, local_rest_identity_enabled
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.authentication.deps import get_caller_context, get_verified_access_claims
from umbod.rest.authentication.membership import RequestCallerSnapshot

from umbod.core.filesystem.uploads import SystemUploadClock, UploadClock, UploadService

from umbod.core.filesystem.access import AccessMetadataService
from umbod.core.filesystem.homes import HomeService
from umbod.infrastructure import create_filesystem_access, create_filesystem_homes

from .errors import filesystem_errors
from .models import BrowseNodeQuery, DownloadQuery
from .runtime import RequestFilesystemRuntime


def get_filesystem_caller(
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    claims: Annotated[JwtClaims, Depends(get_verified_access_claims)],
    runtime: RequestFilesystemRuntime,
    snapshot: RequestCallerSnapshot,
) -> CallerSnapshot:
    if isinstance(snapshot, CallerSnapshot):
        return snapshot
    return CallerSnapshot(
        caller=caller,
        groups=resolve_legacy_group_membership(
            claims.claims, (runtime.settings.mcp.permission_group_claim,), LegacyGroupClaimPolicy.RUNTIME,
        ),
    )


async def get_filesystem_database(runtime: RequestFilesystemRuntime) -> Database:
    with filesystem_errors():
        await runtime.persistence_runtime.readiness.ensure_ready()
        return runtime.persistence_runtime.database


def get_filesystem_identity_resolver(
    runtime: RequestFilesystemRuntime, *, registry: TargetRegistryDependency,
) -> FilesystemIdentityResolver:
    if local_rest_identity_enabled(runtime.settings):
        return LocalDevelopmentIdentityResolver(Principal(
            type=PrincipalType.USER, issuer=LOCAL_DEVELOPMENT_ISSUER,
            id=runtime.settings.admin_authentication.simulated_user_id,
        ))
    return VerifiedIdentityResolver(registry=registry)


async def require_filesystem_identity(
    caller: Annotated[CallerSnapshot, Depends(get_filesystem_caller)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
) -> None:
    with filesystem_errors():
        if isinstance(await resolver.resolve(caller), UnresolvedIdentity):
            raise PermissionDenied()


def get_filesystem_namespaces(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
) -> NamespaceService:
    return create_filesystem_namespaces(database=database, resolver=resolver)


def get_filesystem_homes(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
) -> HomeService:
    return create_filesystem_homes(database=database, resolver=resolver)


def get_filesystem_access(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
) -> AccessMetadataService:
    return create_filesystem_access(database=database, resolver=resolver)


def get_filesystem_browsing(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
) -> FilesystemBrowsing:
    return create_filesystem_browsing(database=database, resolver=resolver)


def get_transfer_authority(
    runtime: RequestFilesystemRuntime, registry: TargetRegistryDependency,
) -> TransferAuthority:
    return TransferAuthority(registry=registry, issuer=filesystem_managed_issuer(runtime.settings))


def get_download_grants(runtime: RequestFilesystemRuntime) -> DownloadGrants:
    return DownloadGrants.production(runtime.settings.filesystem.download_secret)


def get_filesystem_download_delivery(request: Request) -> Literal["auto", "stream"]:
    try:
        return DownloadQuery.model_validate({"delivery": request.query_params.get("delivery", "auto")}).delivery
    except ValidationError as error:
        raise RequestValidationError([
            {**entry, "loc": ("query", *entry["loc"])} for entry in error.errors()
        ]) from error


async def get_filesystem_browse_node_id(
    request: Request,
    caller: Annotated[CallerSnapshot, Depends(get_filesystem_caller)],
    namespaces: Annotated[NamespaceService, Depends(get_filesystem_namespaces)],
) -> NodeId:
    if "node_id" not in request.query_params:
        with filesystem_errors():
            return (await namespaces.list(caller))[0].root_node_id
    try:
        return BrowseNodeQuery.model_validate({"node_id": request.query_params["node_id"]}).node_id
    except ValidationError as error:
        raise RequestValidationError([
            {**entry, "loc": ("query", *entry["loc"])} for entry in error.errors()
        ]) from error


def get_filesystem_explorer(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
) -> FilesystemBrowser:
    return create_filesystem_explorer(database=database, resolver=resolver)


def get_filesystem_sharing(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
    runtime: RequestFilesystemRuntime,
    registry: TargetRegistryDependency,
) -> FilesystemSharing:
    issuer = filesystem_managed_issuer(runtime.settings)
    with filesystem_errors():
        return create_filesystem_sharing(database=database, resolver=resolver, issuer=issuer, registry=registry)


def get_filesystem_upload_limit(runtime: RequestFilesystemRuntime) -> int:
    return runtime.settings.filesystem.upload_max_bytes


async def get_filesystem_content_driver(runtime: RequestFilesystemRuntime) -> ContentDriver:
    with filesystem_errors():
        return runtime.content


def get_filesystem_content(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
    content: Annotated[ContentDriver, Depends(get_filesystem_content_driver)],
    max_bytes: Annotated[int, Depends(get_filesystem_upload_limit)],
) -> FilesystemContent:
    return ContentService(
        resolver, create_filesystem_transactions(database=database), content, max_bytes,
    )


def get_filesystem_upload_clock() -> UploadClock:
    return SystemUploadClock()


def get_filesystem_uploads(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
    content: Annotated[ContentDriver, Depends(get_filesystem_content_driver)],
    max_bytes: Annotated[int, Depends(get_filesystem_upload_limit)],
    clock: Annotated[UploadClock, Depends(get_filesystem_upload_clock)],
) -> UploadService:
    return create_filesystem_uploads(
        database=database, resolver=resolver, content=content, max_upload_bytes=max_bytes, clock=clock,
    )


def get_filesystem_updates(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
) -> FilesystemNodeUpdates:
    return NodeUpdateService(resolver, create_filesystem_transactions(database=database))


def get_filesystem_deletion(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
) -> FilesystemDeletion:
    return DeletionService(resolver, create_filesystem_transactions(database=database))


def get_filesystem_creation(
    database: Annotated[Database, Depends(get_filesystem_database)],
    resolver: Annotated[FilesystemIdentityResolver, Depends(get_filesystem_identity_resolver)],
) -> FilesystemCreation:
    return create_filesystem_creation(database=database, resolver=resolver)
