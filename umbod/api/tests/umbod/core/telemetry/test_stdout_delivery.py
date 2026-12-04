import io
import json
import logging

import pytest

from umbod.core.telemetry import (
    TelemetryExport,
    TelemetrySignal,
    TelemetrySink,
    TelemetryUnavailable,
)
from umbod.core.telemetry.adapters import StdoutTelemetrySink
from umbod.logging import COLLECTOR_OUTAGE_LOGGER, configure_logging


class RejectAllRecords(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return False


class BrokenStdout(io.StringIO):
    def write(self, value: str) -> int:
        raise BrokenPipeError("stdout unavailable")


@pytest.fixture
def batch() -> TelemetryExport:
    return TelemetryExport(
        signal=TelemetrySignal.LOGS,
        payload={
            "resourceLogs": [
                {"scopeLogs": [{"logRecords": [{"body": {"stringValue": "payload"}}]}]}
            ]
        },
        item_count=1,
    )


@pytest.fixture
def sink() -> TelemetrySink:
    return StdoutTelemetrySink()


@pytest.mark.parametrize("profile", ["standard", "concise"])
def test_stdout_delivery_preserves_payload_without_internal_receipt(
    stdout_stream: io.StringIO, sink: TelemetrySink, batch: TelemetryExport,
    monkeypatch: pytest.MonkeyPatch, profile: str,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", profile)
    configure_logging("ingestion-test", "info")
    sink.export(batch)
    record = json.loads(stdout_stream.getvalue())
    assert record["attributes"]["telemetry.payload"] == batch.payload
    assert record["resource"] == {"service.name": "ingestion-test"}
    assert "_umbod_stdout_delivery" not in stdout_stream.getvalue()
    assert "_umbod_telemetry_export" not in stdout_stream.getvalue()


@pytest.mark.parametrize("signal", list(TelemetrySignal))
def test_validated_telemetry_payload_is_not_subject_to_application_metadata_limits(
    stdout_stream: io.StringIO, sink: TelemetrySink, signal: TelemetrySignal
) -> None:
    payload = {"records": [{"nested": {"data": {"value": "x" * 5000}}} for _ in range(70)]}
    batch = TelemetryExport(signal=signal, payload=payload, item_count=70)
    sink.export(batch)
    record = json.loads(stdout_stream.getvalue())
    assert record["attributes"]["telemetry.payload"] == payload
    assert record["attributes"]["telemetry.signal"] == signal.value


def test_generic_application_metadata_cannot_opt_out_of_limits_with_telemetry_field_names(
    stdout_stream: io.StringIO,
) -> None:
    logging.getLogger("umbod.structured").info(
        "Application diagnostic",
        extra={"structured_attributes": {"telemetry.payload": {"value": "x" * 5000}}},
    )
    record = json.loads(stdout_stream.getvalue())
    assert record["attributes"]["telemetry.payload"]["value"] == "[omitted]"


def test_handler_level_filtering_is_reported_as_unavailable(
    stdout_stream: io.StringIO, sink: TelemetrySink, batch: TelemetryExport
) -> None:
    logging.getLogger().handlers[0].setLevel(logging.WARNING)
    with pytest.raises(TelemetryUnavailable):
        sink.export(batch)
    assert stdout_stream.getvalue() == ""


def test_rejecting_handler_filter_is_reported_as_unavailable(
    stdout_stream: io.StringIO, sink: TelemetrySink, batch: TelemetryExport
) -> None:
    logging.getLogger().handlers[0].addFilter(RejectAllRecords())
    with pytest.raises(TelemetryUnavailable):
        sink.export(batch)
    assert stdout_stream.getvalue() == ""


def test_rejecting_logger_filter_is_reported_as_unavailable(
    stdout_stream: io.StringIO, sink: TelemetrySink, batch: TelemetryExport
) -> None:
    logging.getLogger("umbod.structured").addFilter(RejectAllRecords())
    with pytest.raises(TelemetryUnavailable):
        sink.export(batch)
    assert stdout_stream.getvalue() == ""


def test_broken_stdout_is_reported_as_unavailable(
    stdout_stream: io.StringIO, sink: TelemetrySink, batch: TelemetryExport
) -> None:
    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(BrokenStdout())
    with pytest.raises(TelemetryUnavailable):
        sink.export(batch)
    assert stdout_stream.getvalue() == ""


def test_outage_retains_structured_context_on_stderr_when_stdout_breaks(
    stdout_stream: io.StringIO, capsys: pytest.CaptureFixture[str],
) -> None:
    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(BrokenStdout())
    fields = {
        "telemetry.signal": "logs",
        "telemetry.stage": "stdout_delivery",
        "telemetry.reason": "stdout_unavailable",
    }

    logging.getLogger(COLLECTOR_OUTAGE_LOGGER).error(
        "OTLP export unavailable", extra={"structured_attributes": fields},
    )

    record = json.loads(capsys.readouterr().err)
    assert record["attributes"] == {"logger.name": COLLECTOR_OUTAGE_LOGGER, **fields}
    assert stdout_stream.getvalue() == ""


def test_info_level_disabled_is_reported_as_unavailable(
    stdout_stream: io.StringIO, sink: TelemetrySink, batch: TelemetryExport
) -> None:
    logging.getLogger().setLevel(logging.WARNING)
    with pytest.raises(TelemetryUnavailable):
        sink.export(batch)
    assert stdout_stream.getvalue() == ""
