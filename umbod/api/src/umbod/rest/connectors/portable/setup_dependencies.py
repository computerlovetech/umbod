from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from starlette.requests import ClientDisconnect

from umbod.config import AppConfig
from umbod.config.identity_policy import local_development_identity_enabled
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, LOCAL_DEVELOPMENT_ISSUER, SubjectIdentity
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.setup import HttpSetupService, utc_now
from umbod.core.system_settings import SettingsPermissionDenied, SettingsStorageUnavailable
from umbod.rest.authentication.deps import get_caller_context, is_verified_caller
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.system_settings.dependencies import SystemSettingsAccess

from .request_body import read_bounded_body
from .setup_errors import invalid_setup_request, setup_not_found, setup_unavailable


def parse_setup_id(value: str) -> UUID:
    try:
        setup_id = UUID(value)
    except ValueError:
        raise setup_not_found() from None
    if str(setup_id) != value:
        raise setup_not_found()
    return setup_id


async def require_empty_body(request: Request) -> None:
    try:
        body = await read_bounded_body(request, 0)
    except ClientDisconnect:
        raise invalid_setup_request() from None
    if body != b"":
        raise invalid_setup_request()


def _is_workspace_caller(request: Request, caller: CallerContext, config: AppConfig) -> bool:
    if is_verified_caller(caller):
        return True
    if "authorization" in request.headers or config.admin_authentication.jwt_header_name in request.headers:
        return False
    subject = caller.subject
    return (
        local_development_identity_enabled(config)
        and caller.authentication is AuthenticationProvenance.LOCAL_SIMULATION
        and isinstance(subject, SubjectIdentity)
        and subject.issuer == DeclaredIssuer(value=LOCAL_DEVELOPMENT_ISSUER)
        and subject.subject == config.admin_authentication.simulated_user_id
    )


def _require_workspace_request(request: Request, config: AppConfig) -> None:
    origins = request.headers.getlist("origin")
    if origins or request.method != "GET":
        if origins != [config.endpoints.site_base_url]:
            raise setup_not_found()
    if request.headers.get("sec-fetch-site", "none") not in {"none", "same-origin"}:
        raise setup_not_found()
    if request.scope["query_string"]:
        raise invalid_setup_request()


async def _authoring_enabled(settings: SystemSettingsAccess) -> bool:
    try:
        await settings.ensure_ready()
        return await settings.service.get_portable_connectors_enabled(settings.actor)
    except SettingsPermissionDenied:
        raise setup_not_found() from None
    except SettingsStorageUnavailable:
        raise setup_unavailable() from None


def require_setup_access(
    request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    caller: Annotated[CallerContext, Depends(get_caller_context)],
) -> None:
    if not _is_workspace_caller(request, caller, config):
        raise setup_not_found()
    _require_workspace_request(request, config)


async def require_http_setup_access(
    settings: SystemSettingsAccess,
    access: Annotated[None, Depends(require_setup_access)],
) -> None:
    del access
    if not await _authoring_enabled(settings):
        raise setup_not_found()


def get_http_setup_service(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> HttpSetupService:
    database = factories.persistence_runtime.database
    ciphers = factories.connector_ciphers
    http_store = DatabasePortableHttpAuthenticationStore(
        database, ciphers.portable_http, bearer_encryption_available=ciphers.bearer_encryption_available,
    )
    return HttpSetupService(database, http_store, clock=utc_now)


HttpSetupAccess = Annotated[HttpSetupService, Depends(get_http_setup_service)]
