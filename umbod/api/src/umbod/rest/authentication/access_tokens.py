from collections.abc import Mapping
from typing import Protocol

from jwt import get_unverified_header

from fastapi import FastAPI
from pydantic import SecretStr, ValidationError
from starlette.datastructures import Headers

from umbod.config import AppConfig
from umbod.config.identity_policy import local_development_identity_enabled
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER, AuthenticationProvenance
from umbod.core.connectors.downstream_mcp.adapters.identity import machine_identity
from umbod.core.personal_access_tokens import (
    InvalidPersonalAccessToken,
    TokenOwner,
    UntrustedPersonalAccessTokenCaller,
    ValidatePersonalAccessToken,
    create_personal_access_token_service,
    personal_access_token_policy,
)
from umbod.core.personal_access_tokens.ownership import VerifiedPersonalAccessTokenOwnerResolver
from umbod.core.persistence import PersistenceRuntime
from umbod.rest.authentication.authorization import JwtVerificationError, JwtVerificationUnavailable, JwtVerifier
from umbod.rest.authentication.caller import authentication_provenance, verify_workspace_caller
from umbod.rest.authentication.middleware import JwtVerifierFactory


class InvalidAccessToken(Exception):
    pass


class InsufficientScope(Exception):
    pass


class AccessTokenUnavailable(Exception):
    pass


class AccessTokenVerifier(Protocol):
    async def verify(self, token: SecretStr, audience: str, scope: str) -> TokenOwner: ...


def require_bearer_token(headers: Headers) -> SecretStr:
    values = headers.getlist("authorization")
    if len(values) != 1:
        raise InvalidAccessToken()
    scheme, _, token = values[0].partition(" ")
    if scheme.lower() != "bearer" or not token or any(char.isspace() for char in token):
        raise InvalidAccessToken()
    return SecretStr(token)


def _is_user_access_token(claims: Mapping[str, object], token: SecretStr, client_id: str) -> bool:
    if machine_identity(claims):
        return False
    if "token_use" in claims:
        return claims["token_use"] == "access"
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    if client_id and client_id not in audiences:
        return True
    token_type = get_unverified_header(token.get_secret_value()).get("typ")
    return isinstance(token_type, str) and token_type.lower() in ("at+jwt", "application/at+jwt")


class WorkspaceAccessTokenVerifier:
    def __init__(self, runtime: PersistenceRuntime, jwt: JwtVerifier, client_id: str, allow_local: bool) -> None:
        self._runtime = runtime
        self._jwt = jwt
        self._client_id = client_id
        self._allow_local = allow_local

    async def verify(self, token: SecretStr, audience: str, scope: str) -> TokenOwner:
        if token.get_secret_value().startswith("umbod_pat_"):
            return await self._personal_owner(token, audience, scope)
        if authentication_provenance(self._jwt) != AuthenticationProvenance.UPSTREAM_VERIFIED:
            raise InvalidAccessToken()
        try:
            claims, caller = await verify_workspace_caller(self._jwt, token.get_secret_value())
            owner = VerifiedPersonalAccessTokenOwnerResolver().resolve(caller)
        except JwtVerificationUnavailable:
            raise AccessTokenUnavailable() from None
        except (JwtVerificationError, UntrustedPersonalAccessTokenCaller, ValidationError):
            raise InvalidAccessToken() from None
        if not _is_user_access_token(claims.claims, token, self._client_id):
            raise InvalidAccessToken()
        scopes = claims.claims.get("scope", claims.claims.get("scp"))
        if not isinstance(scopes, str) or scope not in scopes.split():
            raise InsufficientScope()
        return owner

    async def _personal_owner(self, token: SecretStr, audience: str, scope: str) -> TokenOwner:
        try:
            await self._runtime.readiness.ensure_ready()
            service = create_personal_access_token_service(
                self._runtime.database, personal_access_token_policy(),
            )
            metadata = await service.validate(ValidatePersonalAccessToken(
                token=token, audience=audience, required_scopes=(scope,),
            ))
        except InvalidPersonalAccessToken:
            raise InvalidAccessToken() from None
        except Exception:
            raise AccessTokenUnavailable() from None
        if metadata.owner.issuer == LOCAL_DEVELOPMENT_ISSUER and not self._allow_local:
            raise InvalidAccessToken()
        return metadata.owner


class RejectingAccessTokenVerifier:
    async def verify(self, token: SecretStr, audience: str, scope: str) -> TokenOwner:
        del token, audience, scope
        raise InvalidAccessToken()


def get_access_token_verifier() -> AccessTokenVerifier:
    return RejectingAccessTokenVerifier()


def install_access_token_verifier(app: FastAPI, runtime: PersistenceRuntime, settings: AppConfig) -> None:
    jwt = JwtVerifierFactory().create(settings)
    allow_local = local_development_identity_enabled(settings)

    def provide_verifier() -> AccessTokenVerifier:
        return WorkspaceAccessTokenVerifier(runtime, jwt, settings.oidc.client_id, allow_local)

    app.dependency_overrides[get_access_token_verifier] = provide_verifier
