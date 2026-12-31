from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette._utils import get_route_path
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

from umbod.config import AppConfig
from umbod.core.group_grants.registry import IdentityRegistrations
from umbod.rest.authentication.authorization import JwtVerificationError, JwtVerifier
from umbod.rest.authentication.caller import verify_workspace_caller
from umbod.rest.authentication.deps import CALLER_CONTEXT_STATE_KEY, VERIFIED_ACCESS_CLAIMS_STATE_KEY
from umbod.rest.authentication.local import local_rest_identity_enabled
from umbod.rest.authentication.middleware import JwtVerifierFactory
from umbod.rest.authentication.tokens import extract_jwt_header_token, extract_request_jwt_token
from umbod.rest.authentication.verifiers import SimulatedJwtVerifier
from umbod.rest.authentication.rest_paths import (
    delegated_download_request, delegated_upload_request, protected_rest_request, within_namespace,
)


class RestAuthenticationMiddleware(BaseHTTPMiddleware):
    def __init__(
        self, app: ASGIApp, settings: AppConfig,
        admin_verifier_factory: JwtVerifierFactory,
        user_verifier_factory: JwtVerifierFactory,
        identities: IdentityRegistrations,
    ) -> None:
        super().__init__(app)
        self._settings = settings
        self._identities = identities
        default_factory = JwtVerifierFactory()
        self._default = default_factory.create(settings)
        self._admin = admin_verifier_factory.create(settings)
        self._user = user_verifier_factory.create(settings)
        self._local = local_rest_identity_enabled(settings)
        self._default_simulation = {
            "default": True,
            "admin": type(admin_verifier_factory) is JwtVerifierFactory,
            "user": type(user_verifier_factory) is JwtVerifierFactory,
        }

    def _selection(self, path: str) -> tuple[str, JwtVerifier]:
        if within_namespace(path, "/api/admin"):
            return "admin", self._admin
        if within_namespace(path, "/api/me"):
            return "user", self._user
        return "default", self._default

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = get_route_path(request.scope)
        if delegated_download_request(request.scope):
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response
        if delegated_upload_request(request.scope):
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        if not protected_rest_request(request.scope) or (
            request.method == "OPTIONS"
            and "origin" in request.headers
            and "access-control-request-method" in request.headers
        ):
            return await call_next(request)
        configured_header = self._settings.admin_authentication.jwt_header_name
        values = request.headers.getlist(configured_header) or request.headers.getlist("Authorization")
        if any(self._identities.reserved(extract_jwt_header_token(value)) for value in values):
            return self._unauthorized()
        token = extract_request_jwt_token(request.headers, configured_header)
        if (
            self._settings.admin_authentication.mode == "disabled"
            and within_namespace(path, "/api/admin")
        ):
            return await call_next(request)
        selection, verifier = self._selection(path)
        default_simulation = self._default_simulation[selection] and type(verifier) is SimulatedJwtVerifier
        if (
            not token and selection != "admin" and not (self._local and default_simulation)
        ) or (default_simulation and not self._local):
            return self._unauthorized()
        try:
            claims, caller = await verify_workspace_caller(verifier, token)
        except JwtVerificationError:
            return self._unauthorized()
        setattr(request.state, VERIFIED_ACCESS_CLAIMS_STATE_KEY, claims)
        setattr(request.state, CALLER_CONTEXT_STATE_KEY, caller)
        response = await call_next(request)
        if response.status_code in (401, 403):
            response.headers["Cache-Control"] = "no-store"
        return response

    def _unauthorized(self) -> JSONResponse:
        return JSONResponse(
            status_code=401, content={"detail": "Unauthorized"},
            headers={"Cache-Control": "no-store"},
        )
