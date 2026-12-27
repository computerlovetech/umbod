from dataclasses import dataclass, field
from functools import partial
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from starlette.requests import ClientDisconnect

from umbod.config import AppConfig
from umbod.config.identity_policy import local_development_identity_enabled
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, LOCAL_DEVELOPMENT_ISSUER, SubjectIdentity
from umbod.core.connectors.downstream_mcp.adapters.identity import machine_identity
from umbod.sdk_runtime import create_sdk_http_store
from umbod.core.connectors.sdk.setup import SdkSetupService, utc_now
from umbod.core.connectors.sdk.setup.factory import create_authorized_sdk_setup
from umbod.core.connectors.sdk.setup.service import installed_setup
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, ReadSession
from umbod.core.system_settings import SettingsPermissionDenied, SettingsStorageUnavailable
from umbod.rest.authentication.authorization import AdminAuthorizationPolicy, JwtClaims
from umbod.rest.authentication.deps import (
    ADMIN_AUTHORIZED_STATE_KEY, get_caller_context, get_verified_access_claims, is_verified_caller, is_workspace_origin,
)
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.system_settings.dependencies import SystemSettingsAccess

from .request_body import read_bounded_body
from .setup_errors import invalid_setup_request, setup_not_found, setup_unavailable


def parse_setup_id(setup_id: str) -> UUID:
    try:
        identifier = UUID(setup_id)
    except ValueError:
        raise setup_not_found() from None
    if str(identifier) != setup_id:
        raise setup_not_found()
    return identifier


async def require_empty_body(request: Request) -> None:
    try:
        body = await read_bounded_body(request, 0)
    except ClientDisconnect:
        raise invalid_setup_request() from None
    if body != b"":
        raise invalid_setup_request()


def is_workspace_caller(request: Request, caller: CallerContext, config: AppConfig) -> bool:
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
    if not is_workspace_origin(request, config):
        raise setup_not_found()
    if request.scope["query_string"]:
        raise invalid_setup_request()


async def _authoring_enabled(settings: SystemSettingsAccess) -> bool:
    try:
        await settings.ensure_ready()
        return await settings.service.get_sdk_connectors_enabled(settings.actor)
    except SettingsPermissionDenied:
        raise setup_not_found() from None
    except SettingsStorageUnavailable:
        raise setup_unavailable() from None


def require_setup_access(
    request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    caller: Annotated[CallerContext, Depends(get_caller_context)],
) -> None:
    if not is_workspace_caller(request, caller, config):
        raise setup_not_found()
    _require_workspace_request(request, config)


def _valid_expiration(caller: CallerContext, claims: JwtClaims) -> bool:
    if "exp" not in claims.claims:
        return caller.authentication is not AuthenticationProvenance.UPSTREAM_VERIFIED
    expires = claims.claims["exp"]
    if isinstance(expires, bool) or not isinstance(expires, (str, int, float)):
        return False
    try:
        return int(expires) > utc_now().timestamp()
    except (ValueError, OverflowError):
        return False


@dataclass(frozen=True, slots=True)
class ConfigurationAuthority:
    request: Request = field(repr=False)
    config: AppConfig = field(repr=False)
    caller: CallerContext = field(repr=False)
    claims: JwtClaims = field(repr=False)

    def current(self) -> bool:
        auth = self.config.admin_authentication
        subject = self.caller.subject
        if not isinstance(subject, SubjectIdentity) or not isinstance(subject.issuer, DeclaredIssuer):
            return False
        if self.caller.authentication is AuthenticationProvenance.UPSTREAM_VERIFIED and subject.issuer.value != self.config.oidc.issuer_url:
            return False
        if self.caller.authentication is AuthenticationProvenance.LOCAL_SIMULATION and not auth.simulated_admin:
            return False
        policy = AdminAuthorizationPolicy(membership_claim=auth.membership_claim, required_membership=auth.required_membership)
        return (
            auth.mode != "disabled"
            and getattr(self.request.state, ADMIN_AUTHORIZED_STATE_KEY, False) is True
            and is_workspace_caller(self.request, self.caller, self.config)
            and not machine_identity(self.claims.claims)
            and bool(subject.subject.strip() and subject.issuer.value.strip())
            and subject.subject == self.claims.claims.get("sub")
            and subject.issuer.value == self.claims.claims.get("iss")
            and policy.is_authorized(self.claims)
            and _valid_expiration(self.caller, self.claims)
        )

    def require_current(self) -> None:
        if not self.current():
            raise setup_not_found()

    async def guard(self, _session: ReadSession) -> bool:
        return self.current()


def get_managed_authority(
    request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    claims: Annotated[JwtClaims, Depends(get_verified_access_claims)],
) -> ConfigurationAuthority:
    return ConfigurationAuthority(request, config, caller, claims)


ManagedAuthority = Annotated[ConfigurationAuthority, Depends(get_managed_authority)]


def require_managed_human(authority: ManagedAuthority) -> None:
    authority.require_current()


async def require_managed_setup_access(
    identifier: Annotated[UUID, Depends(parse_setup_id)], settings: SystemSettingsAccess,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
    authority: ManagedAuthority,
) -> None:
    authority.require_current()
    if await _authoring_enabled(settings):
        return
    try:
        if not await installed_setup(factories.persistence_runtime.database, identifier):
            raise setup_not_found()
    except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
        raise setup_unavailable() from None


def get_sdk_setup_service(
    settings: SystemSettingsAccess,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> SdkSetupService:
    database = factories.persistence_runtime.database
    http_store = create_sdk_http_store(database, factories.connector_ciphers)
    return create_authorized_sdk_setup(database, http_store, clock=utc_now, authoring=partial(_authoring_enabled, settings))


SdkSetupAccess = Annotated[SdkSetupService, Depends(get_sdk_setup_service)]
