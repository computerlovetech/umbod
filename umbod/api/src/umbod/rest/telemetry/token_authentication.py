import hmac
from typing import Protocol

from fastapi import FastAPI
from pydantic import SecretStr
from starlette.datastructures import Headers

from umbod.config import AppConfig, OtlpReceiverConfig
from umbod.config.identity_policy import local_development_identity_enabled
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER
from umbod.core.personal_access_tokens import (
    InvalidPersonalAccessToken,
    TokenOwner,
    ValidatePersonalAccessToken,
    create_personal_access_token_service,
)
from umbod.core.persistence import PersistenceRuntime
from umbod.core.personal_access_tokens.access import (
    TELEMETRY_INGEST_SCOPE,
    TELEMETRY_TOKEN_AUDIENCE,
    personal_access_token_policy,
)
from umbod.core.signals import SignalPublisher
from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics import LogOwnership, OwnedLog, UnownedLog, analytics_owner_id
from umbod.rest.telemetry.errors import TelemetryHttpError
from umbod.rest.telemetry.outages import CollectorOutage, CollectorOutageCause


class TelemetryTokenVerifierOutage(TelemetryHttpError):
    def __init__(self) -> None:
        super().__init__(503, "Telemetry authentication is unavailable")


class TelemetryPersonalAccessTokenVerifier(Protocol):
    async def verify(self, token: SecretStr) -> TokenOwner: ...


class UnavailableTelemetryTokenVerifier:
    async def verify(self, token: SecretStr) -> TokenOwner:
        del token
        raise TelemetryHttpError(401, "Invalid bearer credentials")


class DatabaseTelemetryTokenVerifier:
    def __init__(
        self, runtime: PersistenceRuntime, local_development_tokens_allowed: bool
    ) -> None:
        self._runtime = runtime
        self._local_development_tokens_allowed = local_development_tokens_allowed

    async def verify(self, token: SecretStr) -> TokenOwner:
        try:
            await self._runtime.readiness.ensure_ready()
            service = create_personal_access_token_service(
                self._runtime.database,
                personal_access_token_policy(),
            )
            metadata = await service.validate(
                ValidatePersonalAccessToken(
                    token=token,
                    audience=TELEMETRY_TOKEN_AUDIENCE,
                    required_scopes=(TELEMETRY_INGEST_SCOPE,),
                )
            )
            if (
                metadata.owner.issuer == LOCAL_DEVELOPMENT_ISSUER
                and not self._local_development_tokens_allowed
            ):
                raise InvalidPersonalAccessToken()
            return metadata.owner
        except InvalidPersonalAccessToken:
            raise TelemetryHttpError(401, "Invalid bearer credentials") from None
        except Exception:
            raise TelemetryTokenVerifierOutage() from None


async def authenticate_export(
    signal: TelemetrySignal,
    headers: Headers,
    config: OtlpReceiverConfig,
    personal_tokens: TelemetryPersonalAccessTokenVerifier,
    outages: SignalPublisher[CollectorOutage],
) -> LogOwnership:
    if not config.enabled:
        raise TelemetryHttpError(503, "Telemetry ingestion is disabled")
    if config.allow_unauthenticated:
        return UnownedLog(kind="unowned")
    token = _extract_bearer_token(headers)
    if token.startswith("umbod_pat_"):
        try:
            owner = await personal_tokens.verify(SecretStr(token))
        except TelemetryTokenVerifierOutage:
            outages.send(CollectorOutage(signal, CollectorOutageCause.VERIFIER_UNAVAILABLE))
            raise
        return OwnedLog(kind="owned", owner_id=analytics_owner_id(owner.issuer, owner.subject))
    if not config.bearer_token:
        outages.send(CollectorOutage(signal, CollectorOutageCause.AUTHENTICATION_UNCONFIGURED))
        raise TelemetryHttpError(503, "Telemetry authentication is not configured")
    if not hmac.compare_digest(
        token.encode("utf-8"), config.bearer_token.encode("utf-8")
    ):
        raise TelemetryHttpError(401, "Invalid bearer credentials")
    return UnownedLog(kind="unowned")


def _extract_bearer_token(headers: Headers) -> str:
    authorization_values = headers.getlist("authorization")
    if len(authorization_values) != 1:
        raise TelemetryHttpError(401, "Bearer authentication is required")
    scheme, separator, token = authorization_values[0].partition(" ")
    if scheme.lower() != "bearer" or not separator or not token:
        raise TelemetryHttpError(401, "Bearer authentication is required")
    return token


def get_telemetry_token_verifier() -> TelemetryPersonalAccessTokenVerifier:
    raise RuntimeError("Telemetry token verification is not installed")


def install_unavailable_telemetry_token_verifier(app: FastAPI) -> None:
    def provide_verifier() -> TelemetryPersonalAccessTokenVerifier:
        return UnavailableTelemetryTokenVerifier()

    app.dependency_overrides[get_telemetry_token_verifier] = provide_verifier


def install_telemetry_token_verifier(
    app: FastAPI,
    runtime: PersistenceRuntime,
    settings: AppConfig,
) -> None:
    local_development_tokens_allowed = local_development_identity_enabled(settings)

    def provide_verifier() -> TelemetryPersonalAccessTokenVerifier:
        return DatabaseTelemetryTokenVerifier(runtime, local_development_tokens_allowed)

    app.dependency_overrides[get_telemetry_token_verifier] = provide_verifier
