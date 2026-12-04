import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from umbod.core.telemetry import TelemetrySignal
from umbod.logging import OpenTelemetryJsonFormatter
from umbod.rest.telemetry.outage_logging import CollectorOutageLoggingReceiver
from umbod.rest.telemetry.outages import CollectorOutage, CollectorOutageCause


def test_outage_rate_limit_is_per_tuple_without_extending_the_window(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = 0.0

    def clock() -> float:
        return now

    receiver = CollectorOutageLoggingReceiver(clock)
    stdout_logs = CollectorOutage(TelemetrySignal.LOGS, CollectorOutageCause.STDOUT_UNAVAILABLE)
    stdout_metrics = CollectorOutage(TelemetrySignal.METRICS, CollectorOutageCause.STDOUT_UNAVAILABLE)
    analytics_logs = CollectorOutage(TelemetrySignal.LOGS, CollectorOutageCause.ANALYTICS_UNAVAILABLE)
    receiver(stdout_logs)
    now = 59.9
    receiver(stdout_logs)
    receiver(stdout_metrics)
    receiver(analytics_logs)
    now = 60.0
    receiver(stdout_logs)

    formatter = OpenTelemetryJsonFormatter("test")
    assert [json.loads(formatter.format(record))["attributes"] for record in caplog.records] == [
        _attributes("logs", "stdout_delivery", "stdout_unavailable"),
        _attributes("metrics", "stdout_delivery", "stdout_unavailable"),
        _attributes("logs", "analytics_append", "analytics_unavailable"),
        _attributes("logs", "stdout_delivery", "stdout_unavailable"),
    ]


def _attributes(signal: str, stage: str, reason: str) -> dict[str, str]:
    return {
        "logger.name": "umbod.telemetry.outage",
        "telemetry.signal": signal,
        "telemetry.stage": stage,
        "telemetry.reason": reason,
    }


def test_simultaneous_outages_log_once(caplog: pytest.LogCaptureFixture) -> None:
    def clock() -> float:
        return 0.0

    receiver = CollectorOutageLoggingReceiver(clock)
    outage = CollectorOutage(TelemetrySignal.LOGS, CollectorOutageCause.STDOUT_UNAVAILABLE)
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(receiver, [outage] * 16))

    assert len(caplog.records) == 1
