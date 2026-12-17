import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry

from umbod.config import OtlpReceiverConfig, RuntimeConfig, TelemetryAnalyticsConfig
from umbod.config.telemetry import TelemetryAppConfig
from umbod.core.signals import Signal
from umbod.core.telemetry import TelemetryExport, TelemetrySignal, TelemetrySink, TelemetryUnavailable
from umbod.core.telemetry.analytics import ArchivedSignalBatch, LogAppendBatch, TelemetryAnalyticsUnavailable, TelemetryAnalyticsWriter
from umbod.infrastructure import (
    create_disabled_analytics_runtime,
    create_receiver_app_with_registry,
    create_telemetry_app,
)
from umbod.logging import OpenTelemetryJsonFormatter
from umbod.rest.telemetry.dependencies import get_analytics_writer, get_receiver_config, get_telemetry_sink
from umbod.rest.telemetry.outages import CollectorOutage, CollectorOutageCause, get_collector_outage_publisher


@pytest.mark.parametrize("standalone", [False, True], ids=["embedded", "standalone"])
def test_stdout_outage_logs_once_per_installed_receiver_without_leaking_request(
    standalone: bool, caplog: pytest.LogCaptureFixture,
) -> None:
    for _ in range(2):
        app = _create_receiver(standalone, OtlpReceiverConfig(enabled=True, bearer_token="private-token"))
        app.dependency_overrides[get_telemetry_sink] = _unavailable_sink
        with TestClient(app) as client:
            for _ in range(2):
                response = client.post(
                    "/v1/traces?private-query",
                    headers={"Authorization": "Bearer private-token"},
                    json={"resourceSpans": [{"scopeSpans": [{"spans": [{
                        "name": "private-payload", "traceId": "1234567890abcdef1234567890abcdef",
                        "spanId": "1234567890abcdef",
                    }]}]}]},
                )
                assert response.status_code == 503
                assert response.json() == {"code": 14, "message": "Telemetry logging is unavailable"}

    formatted = [
        OpenTelemetryJsonFormatter("collector").format(record)
        for record in caplog.records if record.name == "umbod.telemetry.outage"
    ]
    assert len(formatted) == 2
    for line in formatted:
        assert "private-" not in line
        assert json.loads(line)["attributes"] == {
            "logger.name": "umbod.telemetry.outage",
            "telemetry.signal": "traces",
            "telemetry.stage": "stdout_delivery",
            "telemetry.reason": "stdout_unavailable",
        }


def test_analytics_outage_is_published_after_stdout_even_if_another_receiver_fails() -> None:
    steps: list[str | CollectorOutage] = []

    class RecordingSink:
        def export(self, batch: TelemetryExport) -> None:
            steps.append("stdout")

    class UnavailableWriter:
        async def append_signal(self, batch: ArchivedSignalBatch) -> None:
            raise AssertionError("Unexpected signal archive write")

        async def append_logs(self, batch: LogAppendBatch) -> None:
            steps.append("analytics")
            raise TelemetryAnalyticsUnavailable("private-archive-path")

    def provide_sink() -> TelemetrySink:
        return RecordingSink()

    def provide_writer() -> TelemetryAnalyticsWriter:
        return UnavailableWriter()

    def fail_receiver(event: CollectorOutage) -> None:
        raise RuntimeError("private-receiver-error")

    app = _create_receiver(False, OtlpReceiverConfig(enabled=True, bearer_token="private-token"))
    app.dependency_overrides[get_telemetry_sink] = provide_sink
    app.dependency_overrides[get_analytics_writer] = provide_writer
    publisher = app.dependency_overrides[get_collector_outage_publisher]()
    assert isinstance(publisher, Signal)
    publisher.connect("test.failing_receiver", fail_receiver)
    publisher.connect("test.recording_receiver", steps.append)

    with TestClient(app) as client:
        response = client.post(
            "/v1/logs",
            headers={"Authorization": "Bearer private-token"},
            json={"resourceLogs": [{"scopeLogs": [{"logRecords": [{"severityText": "INFO"}]}]}]},
        )

    assert response.status_code == 503
    assert response.json() == {"code": 14, "message": "Telemetry analytics is unavailable"}
    assert steps == [
        "stdout", "analytics", CollectorOutage(TelemetrySignal.LOGS, CollectorOutageCause.ANALYTICS_UNAVAILABLE),
    ]


@pytest.mark.parametrize(
    "enabled,configured_token,bearer,expected_status,expected_message,expected_outages",
    [
        (True, "", "private-token", 503, "Telemetry authentication is not configured", [
            CollectorOutage(TelemetrySignal.METRICS, CollectorOutageCause.AUTHENTICATION_UNCONFIGURED),
        ]),
        (True, "configured", "private-token", 401, "Invalid bearer credentials", []),
        (True, "", "umbod_pat_private", 401, "Invalid bearer credentials", []),
        (False, "", "private-token", 503, "Telemetry ingestion is disabled", []),
    ],
    ids=["unconfigured", "invalid-bearer", "no-personal-token-registry", "disabled"],
)
def test_standalone_authentication_only_reports_unconfigured_bearer_authentication(
    enabled: bool, configured_token: str, bearer: str, expected_status: int, expected_message: str,
    expected_outages: list[CollectorOutage],
) -> None:
    def provide_config() -> OtlpReceiverConfig:
        return OtlpReceiverConfig(enabled=enabled, bearer_token=configured_token)

    app = _create_receiver(True, OtlpReceiverConfig(enabled=True, bearer_token="startup-token"))
    app.dependency_overrides[get_receiver_config] = provide_config
    outages: list[CollectorOutage] = []
    publisher = app.dependency_overrides[get_collector_outage_publisher]()
    assert isinstance(publisher, Signal)
    publisher.connect("test.recording_receiver", outages.append)

    with TestClient(app) as client:
        response = client.post(
            "/v1/metrics", content="malformed", headers={"Authorization": f"Bearer {bearer}"},
        )

    assert response.status_code == expected_status
    assert response.json() == {"code": 14 if expected_status == 503 else 16, "message": expected_message}
    assert outages == expected_outages


class UnavailableSink:
    def export(self, batch: TelemetryExport) -> None:
        raise TelemetryUnavailable("private-sink-error")


def _unavailable_sink() -> TelemetrySink:
    return UnavailableSink()


def _create_receiver(standalone: bool, config: OtlpReceiverConfig) -> FastAPI:
    settings = TelemetryAppConfig(
        runtime=RuntimeConfig(),
        otlp_receiver=config,
        telemetry_analytics=TelemetryAnalyticsConfig(enabled=False),
    )
    if standalone:
        return create_telemetry_app(settings)
    return create_receiver_app_with_registry(settings, create_disabled_analytics_runtime(), CollectorRegistry())
