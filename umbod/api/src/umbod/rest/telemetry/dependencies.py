from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request

from umbod.config import OtlpReceiverConfig
from umbod.core.signals import SignalPublisher
from umbod.core.telemetry import TelemetrySignal, TelemetrySink
from umbod.core.telemetry.analytics import (
    LogOwnership,
    OwnedLog,
    UnownedLog,
    analytics_owner_id,
    TelemetryAnalyticsReader,
    TelemetryAnalyticsWriter,
)
from umbod.core.telemetry.adapters import StdoutTelemetrySink
from umbod.core.personal_access_tokens.access import TELEMETRY_INGEST_SCOPE, TELEMETRY_TOKEN_AUDIENCE
from umbod.rest.authentication.access_tokens import (
    AccessTokenUnavailable,
    AccessTokenVerifier,
    InsufficientScope,
    InvalidAccessToken,
    get_access_token_verifier,
    require_bearer_token,
)
from umbod.rest.telemetry.errors import TelemetryHttpError
from umbod.rest.telemetry.outages import CollectorOutage, CollectorOutageCause, get_collector_outage_publisher


def get_receiver_config() -> OtlpReceiverConfig:
    raise RuntimeError("OTLP receiver configuration is not installed")


def get_telemetry_sink() -> TelemetrySink:
    return StdoutTelemetrySink()


def get_raw_archive_all_signals() -> bool:
    raise RuntimeError("Telemetry archive scope is not installed")


def get_raw_archive_enabled() -> bool:
    raise RuntimeError("Telemetry raw archive configuration is not installed")


def get_analytics_writer() -> TelemetryAnalyticsWriter:
    raise RuntimeError("Telemetry analytics writer is not installed")


def get_analytics_reader() -> TelemetryAnalyticsReader:
    raise RuntimeError("Telemetry analytics reader is not installed")


def export_authentication_dependency(
    signal: TelemetrySignal,
) -> Callable[
    [Request, OtlpReceiverConfig, AccessTokenVerifier, SignalPublisher[CollectorOutage]],
    Awaitable[LogOwnership],
]:
    async def provide_owner(
        request: Request,
        config: Annotated[OtlpReceiverConfig, Depends(get_receiver_config)],
        verifier: Annotated[AccessTokenVerifier, Depends(get_access_token_verifier)],
        outages: Annotated[SignalPublisher[CollectorOutage], Depends(get_collector_outage_publisher)],
    ) -> LogOwnership:
        if not config.enabled:
            raise TelemetryHttpError(503, "Telemetry ingestion is disabled")
        if config.allow_unauthenticated and "authorization" not in request.headers:
            return UnownedLog(kind="unowned")
        try:
            token = require_bearer_token(request.headers)
        except InvalidAccessToken:
            raise TelemetryHttpError(401, "Bearer authentication is required") from None
        try:
            owner = await verifier.verify(token, TELEMETRY_TOKEN_AUDIENCE, TELEMETRY_INGEST_SCOPE)
        except InvalidAccessToken:
            raise TelemetryHttpError(401, "Invalid bearer credentials") from None
        except InsufficientScope:
            raise TelemetryHttpError(403, "Insufficient scope") from None
        except AccessTokenUnavailable:
            outages.send(CollectorOutage(signal, CollectorOutageCause.VERIFIER_UNAVAILABLE))
            raise TelemetryHttpError(503, "Telemetry authentication is unavailable") from None
        return OwnedLog(kind="owned", owner_id=analytics_owner_id(owner.issuer, owner.subject))

    return provide_owner
