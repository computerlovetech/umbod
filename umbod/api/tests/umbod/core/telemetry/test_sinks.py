import io
import json
import logging

import pytest
from pydantic import ValidationError

from umbod.core.telemetry import (
    TelemetryExport,
    TelemetrySignal,
    TelemetrySink,
    TelemetryUnavailable,
)
from umbod.core.telemetry.adapters import InMemoryTelemetrySink, StdoutTelemetrySink


@pytest.fixture
def structured_output(stdout_stream: io.StringIO) -> io.StringIO:
    return stdout_stream


def test_memory_sink_appends_only_nonempty_batches() -> None:
    adapter = InMemoryTelemetrySink(is_available=True)
    sink: TelemetrySink = adapter
    batch = TelemetryExport(
        signal=TelemetrySignal.LOGS, payload={"source": "preserved"}, item_count=1
    )
    sink.export(TelemetryExport(signal=TelemetrySignal.LOGS, payload={}, item_count=0))
    sink.export(batch)
    assert adapter.batches == [batch]


@pytest.mark.parametrize("item_count", [0, 1])
def test_unavailable_memory_sink_rejects_exports(item_count: int) -> None:
    sink: TelemetrySink = InMemoryTelemetrySink(is_available=False)
    with pytest.raises(TelemetryUnavailable):
        sink.export(
            TelemetryExport(
                signal=TelemetrySignal.LOGS, payload={}, item_count=item_count
            )
        )


def test_export_requires_all_fields_and_nonnegative_count() -> None:
    with pytest.raises(ValidationError):
        TelemetryExport(signal=TelemetrySignal.LOGS, payload={})
    with pytest.raises(ValidationError):
        TelemetryExport(signal=TelemetrySignal.LOGS, payload={}, item_count=-1)


def test_export_fields_are_immutable() -> None:
    batch = TelemetryExport(signal=TelemetrySignal.LOGS, payload={}, item_count=0)
    with pytest.raises(ValidationError):
        batch.item_count = 1


@pytest.mark.parametrize("signal", list(TelemetrySignal))
def test_stdout_sink_emits_structured_source_without_outer_trace(
    signal: TelemetrySignal, structured_output: io.StringIO
) -> None:
    sink: TelemetrySink = StdoutTelemetrySink()
    payload = {"timestamp": "18446744073709551615", "nested": {"traceId": "a" * 32}}
    sink.export(TelemetryExport(signal=signal, payload=payload, item_count=1))
    record = json.loads(structured_output.getvalue())
    assert record["body"] == "Telemetry export received"
    assert record["severity_text"] == "INFO"
    assert record["attributes"]["event.name"] == "umbod.telemetry.export"
    assert record["attributes"]["telemetry.signal"] == signal.value
    assert record["attributes"]["telemetry.payload"] == payload
    assert "trace_id" not in record and "span_id" not in record


def test_stdout_empty_export_emits_nothing(structured_output: io.StringIO) -> None:
    sink: TelemetrySink = StdoutTelemetrySink()
    sink.export(TelemetryExport(signal=TelemetrySignal.LOGS, payload={}, item_count=0))
    assert structured_output.getvalue() == ""


@pytest.mark.parametrize("item_count", [0, 1])
def test_stdout_filtered_info_is_unavailable(
    item_count: int, structured_output: io.StringIO
) -> None:
    logging.getLogger("umbod.structured").setLevel(logging.WARNING)
    sink: TelemetrySink = StdoutTelemetrySink()
    with pytest.raises(TelemetryUnavailable):
        sink.export(
            TelemetryExport(
                signal=TelemetrySignal.LOGS, payload={}, item_count=item_count
            )
        )
    assert structured_output.getvalue() == ""


@pytest.mark.parametrize("ambient_failure", [False, True])
def test_stdout_observable_emitter_failure_is_safe(
    structured_output: io.StringIO, ambient_failure: bool,
) -> None:
    records: list[logging.LogRecord] = []

    class FailingFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            records.append(record)
            raise RuntimeError("private payload")

    failing_filter = FailingFilter()
    logger = logging.getLogger("umbod.structured")
    logger.addFilter(failing_filter)
    try:
        sink: TelemetrySink = StdoutTelemetrySink()
        batch = TelemetryExport(
            signal=TelemetrySignal.LOGS, payload={"private": "data"}, item_count=1
        )
        expected_failure = pytest.raises(TelemetryUnavailable, match=r"^Telemetry sink unavailable$")
        if ambient_failure:
            try:
                raise RuntimeError("private caller failure")
            except RuntimeError:
                with expected_failure as error:
                    sink.export(batch)
        else:
            with expected_failure as error:
                sink.export(batch)
        assert error.value.__cause__ is None
        assert error.value.__context__ is None
        assert structured_output.getvalue() == ""
        assert len(records) == 1
        assert records[0].getMessage() == "Telemetry export received"
    finally:
        logger.removeFilter(failing_filter)
