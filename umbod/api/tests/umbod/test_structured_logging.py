import json
from dataclasses import FrozenInstanceError
from enum import StrEnum
from typing import cast

import pytest

from umbod.logging import LogSeverity, StructuredAttributeValue, StructuredLogRecord, format_structured_record


class UnsafeStringification:
    def __str__(self) -> str:
        raise AssertionError("Unexpected stringification")

    def __repr__(self) -> str:
        raise AssertionError("Unexpected representation")


class DiagnosticStatus(StrEnum):
    STATUS = "status"
    SUCCESS = "success"

    def __str__(self) -> str:
        raise AssertionError("Unexpected enum stringification")


def test_structured_record_defensively_copies_scalar_attributes() -> None:
    attributes: dict[str, StructuredAttributeValue] = {DiagnosticStatus.STATUS: DiagnosticStatus.SUCCESS}
    record = StructuredLogRecord("started", LogSeverity.INFO, "test.started", attributes)
    attributes[DiagnosticStatus.STATUS] = "changed"

    assert record.attributes == {"status": "success"}
    assert type(next(iter(record.attributes))) is str
    assert type(record.attributes["status"]) is str
    with pytest.raises(TypeError):
        cast(dict[str, StructuredAttributeValue], record.attributes)["status"] = "changed"
    with pytest.raises(FrozenInstanceError):
        setattr(record, "body", "changed")


@pytest.mark.parametrize("value", [UnsafeStringification(), {"unsafe": "nested"}, None, 1 << 256, float("nan"), float("inf"), "x" * 4097], ids=[
    "object", "nested", "null", "oversized_integer", "nan", "infinity", "oversized_string",
])
def test_structured_record_omits_unsupported_values_without_stringifying(value: object) -> None:
    record = StructuredLogRecord(
        "started", LogSeverity.INFO, "test.started", {"detail": cast(StructuredAttributeValue, value)},
    )

    assert record.attributes == {"detail": "[omitted]"}


def test_structured_record_preserves_bounded_scalar_values_and_stack_frames() -> None:
    stacktrace = '  File "adapter.py", line 1, in execute\n' * 200
    record = StructuredLogRecord("failed", LogSeverity.ERROR, "test.failed", {
        "exception.stacktrace": stacktrace, "x" * 128: "z" * 4096,
        "count": (1 << 256) - 1, "duration": 12.5, "received": True,
    })

    payload = json.loads(format_structured_record("test", record))
    attributes = payload["attributes"]
    assert attributes["x" * 128] == "z" * 4096
    assert attributes["count"] == (1 << 256) - 1
    assert attributes["duration"] == 12.5
    assert attributes["received"] is True
    assert len(attributes["exception.stacktrace"]) <= 4096
    assert 'File "adapter.py"' in attributes["exception.stacktrace"]
    assert attributes["exception.stacktrace"].endswith("[stacktrace truncated]")


@pytest.mark.parametrize(("count", "retained", "omitted"), [(62, 62, False), (100, 61, True)])
def test_structured_record_bounds_metadata_without_losing_wire_identity(count: int, retained: int, omitted: bool) -> None:
    attributes = {f"field.{index}": index for index in range(count)}
    record = StructuredLogRecord("started", LogSeverity.INFO, "test.started", attributes, request_id="a" * 32)

    serialized = json.loads(format_structured_record("test", record))["attributes"]

    assert len(serialized) == 65
    assert sum(key.startswith("field.") for key in serialized) == retained
    assert f"field.{retained}" not in serialized
    assert serialized.get("logging.metadata.omitted", False) is omitted
    assert serialized["event.name"] == "test.started"
    assert serialized["request.id"] == "a" * 32


@pytest.mark.parametrize("request_id", [None, "A" * 32, "x" * 32, "a" * 31, "a" * 33, "a" * 32 + "\n", "b" * 32])
def test_structured_record_metadata_cannot_override_wire_fields(request_id: str | None) -> None:
    record = StructuredLogRecord(
        "started", LogSeverity.INFO, "test.started",
        {key: "forged" for key in ("event.name", "request.id", "logger.name", "trace_id", "span_id", "x" * 129, "")},
        trace_id="a" * 32, span_id="legacy-span", request_id=request_id,
    )

    payload = json.loads(format_structured_record("test", record))

    expected: dict[str, StructuredAttributeValue] = {
        "event.name": "test.started", "logger.name": "umbod.structured", "logging.metadata.omitted": True,
    }
    if request_id == "b" * 32:
        expected["request.id"] = request_id
    assert payload["attributes"] == expected
    assert "request.id" not in payload
    assert payload["trace_id"] == "a" * 32
    assert payload["span_id"] == "legacy-span"


@pytest.mark.parametrize("event_name", ["", "test", "TEST.started", "test..started", "test started", "test." + "x" * 124])
def test_structured_record_rejects_noncanonical_event_name(event_name: str) -> None:
    with pytest.raises(ValueError, match="machine event name"):
        StructuredLogRecord("started", LogSeverity.INFO, event_name, {})


def test_structured_record_rejects_plain_string_severity() -> None:
    with pytest.raises(TypeError, match="LogSeverity"):
        StructuredLogRecord("started", cast(LogSeverity, "INFO"), "test.started", {})


@pytest.mark.parametrize(("severity", "severity_number"), [
    (LogSeverity.DEBUG, 5), (LogSeverity.INFO, 9), (LogSeverity.WARNING, 13),
    (LogSeverity.ERROR, 17), (LogSeverity.CRITICAL, 21),
])
def test_structured_record_preserves_otlp_severity(severity: LogSeverity, severity_number: int) -> None:
    record = StructuredLogRecord("started", severity, "test.started", {})

    payload = json.loads(format_structured_record("test", record))

    assert payload["severity_text"] == severity.name
    assert payload["severity_number"] == severity_number
