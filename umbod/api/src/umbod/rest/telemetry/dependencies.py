from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request

from umbod.config import OtlpReceiverConfig
from umbod.core.signals import SignalPublisher
from umbod.core.telemetry import TelemetrySignal, TelemetrySink
from umbod.core.telemetry.analytics import (
    LogOwnership,
    TelemetryAnalyticsReader,
    TelemetryAnalyticsWriter,
)
from umbod.core.telemetry.adapters import StdoutTelemetrySink
from umbod.rest.telemetry.outages import CollectorOutage, get_collector_outage_publisher
from umbod.rest.telemetry.token_authentication import (
    TelemetryPersonalAccessTokenVerifier,
    authenticate_export,
    get_telemetry_token_verifier,
)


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
    [Request, OtlpReceiverConfig, TelemetryPersonalAccessTokenVerifier, SignalPublisher[CollectorOutage]],
    Awaitable[LogOwnership],
]:
    async def provide_owner(
        request: Request,
        config: Annotated[OtlpReceiverConfig, Depends(get_receiver_config)],
        personal_tokens: Annotated[
            TelemetryPersonalAccessTokenVerifier, Depends(get_telemetry_token_verifier)
        ],
        outages: Annotated[SignalPublisher[CollectorOutage], Depends(get_collector_outage_publisher)],
    ) -> LogOwnership:
        return await authenticate_export(signal, request.headers, config, personal_tokens, outages)

    return provide_owner
