from time import monotonic

from fastapi import FastAPI

from umbod.core.activity.ports import CollectionReader, CollectionReaderProvider
from umbod.core.diagnostics import PublishingSignalFailureHandler
from umbod.core.signals import Signal, SignalFailureHandler, SignalPublisher
from umbod.logging import create_application_failure_signal
from umbod.rest.telemetry.metrics import CollectorMetricsRecorder
from umbod.rest.telemetry.middleware import CollectorObservationsMiddleware
from umbod.rest.telemetry.observations import (
    AcceptedCollectorLogs, CompletedCollectorRequest, get_accepted_logs_publisher,
)

from umbod.config import AppConfig, OtlpReceiverConfig
from umbod.config.telemetry import TelemetryAppConfig
from umbod.core.telemetry.analytics import (
    TelemetryAnalyticsReader,
    TelemetryAnalyticsRuntime,
    TelemetryAnalyticsWriter,
)
from umbod.infrastructure import create_disabled_analytics_runtime
from umbod.rest.activity.deps import get_collection_reader
from umbod.rest.telemetry.dependencies import (
    get_analytics_reader,
    get_analytics_writer,
    get_raw_archive_all_signals,
    get_raw_archive_enabled,
    get_receiver_config,
)
from umbod.rest.telemetry.errors import TelemetryHttpError
from umbod.rest.telemetry.outage_logging import CollectorOutageLoggingReceiver
from umbod.rest.telemetry.outages import CollectorOutage, get_collector_outage_publisher
from umbod.rest.telemetry.responses import telemetry_error_response
from umbod.rest.telemetry.routes import router
from umbod.rest.telemetry.token_authentication import install_unavailable_telemetry_token_verifier


def install_telemetry_receiver(
    app: FastAPI, config: AppConfig | TelemetryAppConfig, metrics: CollectorMetricsRecorder,
) -> None:
    if config.otlp_receiver.allow_unauthenticated and config.runtime.profile != "local":
        raise ValueError("Unauthenticated telemetry ingestion is only allowed locally")

    failure_handler = PublishingSignalFailureHandler(create_application_failure_signal())
    completed_requests = Signal[CompletedCollectorRequest](failure_handler)
    accepted_logs = Signal[AcceptedCollectorLogs](failure_handler)
    completed_requests.connect("collector.requests.metrics", metrics.record_request)
    accepted_logs.connect("collector.logs.metrics", metrics.record_logs)

    def provide_accepted_logs() -> SignalPublisher[AcceptedCollectorLogs]:
        return accepted_logs

    app.dependency_overrides[get_accepted_logs_publisher] = provide_accepted_logs
    _install_outage_diagnostics(app, failure_handler)
    app.add_middleware(CollectorObservationsMiddleware, completed_requests=completed_requests)

    def provide_receiver_config() -> OtlpReceiverConfig:
        return config.otlp_receiver

    install_analytics_dependencies(app, create_disabled_analytics_runtime())
    install_unavailable_telemetry_token_verifier(app)

    def provide_raw_archive_all_signals() -> bool:
        return config.telemetry_analytics.raw_archive_all_signals

    def provide_raw_archive_enabled() -> bool:
        return config.telemetry_analytics.raw_archive_enabled

    app.dependency_overrides[get_receiver_config] = provide_receiver_config
    app.dependency_overrides[get_raw_archive_all_signals] = provide_raw_archive_all_signals
    app.dependency_overrides[get_raw_archive_enabled] = provide_raw_archive_enabled
    app.add_exception_handler(TelemetryHttpError, telemetry_error_response)
    app.include_router(router)


def _install_outage_diagnostics(app: FastAPI, failure_handler: SignalFailureHandler) -> None:
    outages = Signal[CollectorOutage](failure_handler)
    outages.connect("collector.outage.logging", CollectorOutageLoggingReceiver(monotonic))

    def provide_outages() -> SignalPublisher[CollectorOutage]:
        return outages

    app.dependency_overrides[get_collector_outage_publisher] = provide_outages


def install_analytics_dependencies(app: FastAPI, runtime: TelemetryAnalyticsRuntime) -> None:
    def provide_writer() -> TelemetryAnalyticsWriter:
        return runtime.create_writer()

    def provide_reader() -> TelemetryAnalyticsReader:
        return runtime.create_reader()

    app.dependency_overrides[get_analytics_writer] = provide_writer
    app.dependency_overrides[get_analytics_reader] = provide_reader


def install_collection_dependency(app: FastAPI, runtime: TelemetryAnalyticsRuntime) -> None:
    if not isinstance(runtime, CollectionReaderProvider):
        return

    def provide_collection_reader() -> CollectionReader:
        return runtime.create_collection_reader()

    app.dependency_overrides[get_collection_reader] = provide_collection_reader
