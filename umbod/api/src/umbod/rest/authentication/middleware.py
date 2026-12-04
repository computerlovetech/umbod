from typing import Literal, Protocol

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

from umbod.hosting.config import RuntimeConfig
from umbod.config.identity_policy import local_development_runtime
from umbod.core.callers import AuthenticationProvenance, CallerContext
from umbod.rest.authentication.authorization import (
    AdminAuthorizationPolicy,
    AdminAuthorizationService,
    JwtClaims,
    JwtVerificationError,
    JwtVerifier,
)
from umbod.rest.authentication.caller import (
    caller_context_from_claims,
    authentication_provenance,
)
from umbod.rest.authentication.deps import (
    ADMIN_AUTHORIZED_STATE_KEY,
    CALLER_CONTEXT_STATE_KEY,
    VERIFIED_ACCESS_CLAIMS_STATE_KEY,
)
from umbod.rest.authentication.tokens import extract_request_jwt_token
from umbod.rest.authentication.verifiers import (
    ProductionJwksJwtVerifier,
    RejectingJwtVerifier,
    SemanticJwtVerifier,
    SimulatedJwtVerifier,
    verify_request_jwt,
)


class AdminAuthenticationModeSettingsPort(Protocol):
    mode: Literal["disabled", "jwt", "simulation"]


class AdminJwtVerifierSettingsPort(AdminAuthenticationModeSettingsPort, Protocol):
    environment: Literal["development", "production"]
    jwks_url: str


class AdminAuthorizationPolicySettingsPort(Protocol):
    membership_claim: str
    required_membership: str


class AdminRequestAuthenticationSettingsPort(
    AdminAuthenticationModeSettingsPort, Protocol
):
    debug_enabled: bool
    jwt_header_name: str
    simulated_admin: bool
    simulated_user_id: str
    simulated_user_email: str
    simulated_user_name: str


class AdminAuthenticationSettingsPort(
    AdminJwtVerifierSettingsPort,
    AdminAuthorizationPolicySettingsPort,
    AdminRequestAuthenticationSettingsPort,
    Protocol,
):
    pass


class AdminOidcSettingsPort(Protocol):
    issuer_url: str
    audience: str


class APISettingsPort(Protocol):
    runtime: RuntimeConfig
    admin_authentication: AdminAuthenticationSettingsPort
    oidc: AdminOidcSettingsPort


class AdminAuthorizationServicePort(Protocol):
    def verify_claims(self, token: str) -> JwtClaims: ...

    def is_authorized(self, claims: JwtClaims) -> bool: ...


class AdminAuthorizationServiceFactoryPort(Protocol):
    def create(self, settings: APISettingsPort) -> AdminAuthorizationServicePort: ...


class AdminAuthenticationStrategy(Protocol):
    async def authenticate(self, request: Request) -> Response | None: ...


class JwtVerifierFactory:
    def create(self, settings: APISettingsPort) -> JwtVerifier:
        authentication_settings = settings.admin_authentication
        local_dev = local_development_runtime(settings.runtime)
        if authentication_settings.mode == "simulation":
            if not local_dev or authentication_settings.environment != "development":
                return RejectingJwtVerifier()
            return SimulatedJwtVerifier(
                authentication_settings.simulated_user_id,
                authentication_settings.simulated_user_email,
                authentication_settings.simulated_user_name,
                authentication_settings.membership_claim,
                authentication_settings.required_membership,
                authentication_settings.simulated_admin,
            )
        if authentication_settings.mode != "jwt":
            return RejectingJwtVerifier()
        if local_dev and authentication_settings.environment == "development":
            return SemanticJwtVerifier()
        if authentication_settings.environment == "production" or all(value.strip() for value in (
            authentication_settings.jwks_url, settings.oidc.issuer_url, settings.oidc.audience,
        )):
            return ProductionJwksJwtVerifier(
                authentication_settings.jwks_url,
                settings.oidc.issuer_url,
                settings.oidc.audience,
            )
        return RejectingJwtVerifier()


class AdminAuthorizationServiceFactory:
    def __init__(self, jwt_verifier_factory: JwtVerifierFactory) -> None:
        self.jwt_verifier_factory = jwt_verifier_factory

    def create(self, settings: APISettingsPort) -> AdminAuthorizationServicePort:
        authentication_settings = settings.admin_authentication
        return AdminAuthorizationService(
            self.jwt_verifier_factory.create(settings),
            AdminAuthorizationPolicy(
                membership_claim=authentication_settings.membership_claim,
                required_membership=authentication_settings.required_membership,
            ),
        )


class JwtAdminAuthenticationStrategy:
    def __init__(
        self, jwt_header_name: str, authorization_service: AdminAuthorizationServicePort
    ) -> None:
        self.jwt_header_name = jwt_header_name
        self.authorization_service = authorization_service

    async def authenticate(self, request: Request) -> Response | None:
        accepted_claims = getattr(request.state, VERIFIED_ACCESS_CLAIMS_STATE_KEY, None)
        accepted_context = getattr(request.state, CALLER_CONTEXT_STATE_KEY, None)
        if isinstance(accepted_claims, JwtClaims) and isinstance(accepted_context, CallerContext):
            if not self.authorization_service.is_authorized(accepted_claims):
                return JSONResponse(
                    status_code=403, content={"detail": "Forbidden"},
                    headers={"Cache-Control": "no-store"},
                )
            return None
        token = extract_request_jwt_token(request.headers, self.jwt_header_name)
        service = self.authorization_service
        try:
            if type(service) is AdminAuthorizationService:
                claims = await verify_request_jwt(service.jwt_verifier, token)
            else:
                claims = service.verify_claims(token)
        except JwtVerificationError:
            return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
        if not service.is_authorized(claims):
            return JSONResponse(status_code=403, content={"detail": "Forbidden"})
        provenance = AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED
        if type(service) is AdminAuthorizationService:
            provenance = authentication_provenance(service.jwt_verifier)
        context = caller_context_from_claims(claims, provenance)
        setattr(request.state, VERIFIED_ACCESS_CLAIMS_STATE_KEY, claims)
        setattr(request.state, CALLER_CONTEXT_STATE_KEY, context)
        return None


class AdminAuthenticationStrategyFactory:
    def __init__(
        self, authorization_service_factory: AdminAuthorizationServiceFactoryPort
    ) -> None:
        self.authorization_service_factory = authorization_service_factory

    def create(self, settings: APISettingsPort) -> AdminAuthenticationStrategy:
        authentication_settings = settings.admin_authentication
        return JwtAdminAuthenticationStrategy(
            authentication_settings.jwt_header_name,
            self.authorization_service_factory.create(settings),
        )


class AdminAuthenticationMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app: ASGIApp,
        strategy: AdminAuthenticationStrategy,
    ) -> None:
        super().__init__(app)
        self.strategy = strategy

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        authentication_response = await self.strategy.authenticate(request)
        if authentication_response is not None:
            return authentication_response
        setattr(request.state, ADMIN_AUTHORIZED_STATE_KEY, True)
        return await call_next(request)


class SuppliedJwtVerifierFactory(JwtVerifierFactory):
    """Explicit deployment composition; operator auth recipes stay unchanged."""

    def __init__(self, verifier: JwtVerifier) -> None:
        self.verifier = verifier

    def create(self, settings: APISettingsPort) -> JwtVerifier:
        if isinstance(self.verifier, (SimulatedJwtVerifier, SemanticJwtVerifier)) and not local_development_runtime(settings.runtime):
            return RejectingJwtVerifier()
        return self.verifier
