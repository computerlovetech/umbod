import json
import logging
from hashlib import sha256
from typing import Any, Literal

import pytest
from pydantic import ValidationError

from tests.support.application_failures import CapturingApplicationFailures
from umbod.core.diagnostics import (
    ApplicationFailure,
    ApplicationFailureKind,
    CorrelatedFailureContext,
    NoFailureContext,
    PersonalTransportCleanupFailure,
    SignalFailureContext,
    report_application_failure,
)
from umbod.http_metadata import request_id_context
from umbod.logging import OpenTelemetryJsonFormatter, create_application_failure_signal


def test_subscribers_observe_only_immutable_sanitized_snapshot() -> None:
    failures = CapturingApplicationFailures()
    signal = create_application_failure_signal()
    signal.connect("capture", failures.send)
    error = RuntimeError("token=https://private.example/payload")

    report_application_failure(
        signal, ApplicationFailureKind.SIGNAL_RECEIVER, error,
        SignalFailureContext("private-receiver"),
    )
    error.args = ("changed",)

    assert len(failures.events) == 1
    event = failures.events[0]
    attributes = dict(event.attributes)
    assert attributes["receiver.name_hash"] == sha256(b"private-receiver").hexdigest()
    serialized = event.model_dump_json()
    assert "private" not in serialized
    assert "changed" not in serialized
    assert "token=" not in serialized
    assert not hasattr(event, "error")
    assert not hasattr(event, "traceback")
    with pytest.raises(ValidationError, match="frozen"):
        event.kind = ApplicationFailureKind.AUDIT_SINK
    with pytest.raises(TypeError):
        event.attributes[0] = ("reason", "changed")


@pytest.mark.parametrize(
    ("context", "expected_trace", "expected_span"),
    [
        (CorrelatedFailureContext("a" * 32, "b" * 16), "a" * 32, "b" * 16),
        (CorrelatedFailureContext("a" * 32, None), "a" * 32, None),
        (CorrelatedFailureContext("https://private.example", "secret-token"), "[omitted]", "[omitted]"),
    ],
)
def test_correlation_is_sanitized_before_dispatch(
    context: CorrelatedFailureContext, expected_trace: str, expected_span: str | None,
) -> None:
    failures = CapturingApplicationFailures()

    report_application_failure(failures, ApplicationFailureKind.AUDIT_SINK, RuntimeError("secret"), context)

    event = failures.events[0]
    assert event.correlation == CorrelatedFailureContext(expected_trace, expected_span)
    serialized = event.model_dump_json()
    assert "private" not in serialized
    assert "secret" not in serialized


@pytest.mark.parametrize("receiver", ["application.failure.logging", "mcp.invocation.logging", "private-receiver"])
def test_receiver_identifiers_are_allowlisted_or_hashed(receiver: str) -> None:
    failures = CapturingApplicationFailures()

    report_application_failure(
        failures, ApplicationFailureKind.SIGNAL_RECEIVER, RuntimeError("secret"), SignalFailureContext(receiver),
    )

    attributes = dict(failures.events[0].attributes)
    if receiver == "private-receiver":
        assert attributes["receiver.name"] == "unrecognized"
        assert attributes["receiver.name_hash"] == sha256(receiver.encode()).hexdigest()
        assert receiver not in failures.events[0].model_dump_json()
    else:
        assert attributes["receiver.name"] == receiver
        assert "receiver.name_hash" not in attributes


def test_configured_signal_emits_exactly_one_safe_json_record(caplog: pytest.LogCaptureFixture) -> None:
    signal = create_application_failure_signal()

    with request_id_context("c" * 32):
        report_application_failure(signal, ApplicationFailureKind.AUDIT_SINK, RuntimeError("secret"), NoFailureContext())

    assert len(caplog.records) == 1
    payload = json.loads(OpenTelemetryJsonFormatter("test").format(caplog.records[0]))
    assert payload["body"] == "MCP audit logging failed"
    assert payload["severity_text"] == "ERROR"
    assert payload["severity_number"] == 17
    assert payload["attributes"]["logger.name"] == "umbod.application.failure"
    assert payload["attributes"]["event.name"] == "application.failure"
    assert "request.id" not in payload["attributes"]
    assert payload["attributes"]["reason"] == "sink_failed"
    assert "secret" not in json.dumps(payload)


@pytest.mark.parametrize("fallback_fails", [False, True])
def test_logging_receiver_failure_is_terminal_and_other_receivers_continue(
    monkeypatch: pytest.MonkeyPatch, fallback_fails: bool,
) -> None:
    calls: list[dict[str, Any]] = []
    failures = CapturingApplicationFailures()
    signal = create_application_failure_signal()
    signal.connect("capture", failures.send)

    def fail_logging(level: int, message: str, *, extra: dict[str, Any]) -> None:
        calls.append(extra)
        if len(calls) == 1 or fallback_fails:
            raise RuntimeError("secret-token")

    monkeypatch.setattr(logging.getLogger("umbod.application.failure"), "log", fail_logging)

    report_application_failure(signal, ApplicationFailureKind.AUDIT_SINK, RuntimeError("secret"), NoFailureContext())

    assert len(calls) == 2
    assert len(failures.events) == 1
    assert signal.unreported_receiver_failures == int(fallback_fails)
    assert calls[1]["structured_attributes"]["reason"] == "receiver_failed"
    assert calls[1]["structured_attributes"]["receiver.name"] == "application.failure.logging"
    assert "secret" not in json.dumps(calls)


@pytest.mark.parametrize(
    ("resource", "reason", "elapsed_ms", "severity"),
    [
        ("sdk_client", "timeout", 253, "WARNING"),
        ("http_bridge", "close_error", 3, "ERROR"),
    ],
)
def test_cleanup_failure_survives_observer_failure_as_one_safe_record(
    caplog: pytest.LogCaptureFixture,
    resource: Literal["sdk_client", "http_bridge"],
    reason: Literal["timeout", "close_error"],
    elapsed_ms: int,
    severity: str,
) -> None:
    signal = create_application_failure_signal()
    failures = CapturingApplicationFailures()

    def fail(event: ApplicationFailure) -> None:
        raise RuntimeError("secret-token")

    signal.connect("private-receiver", fail)
    signal.connect("capture", failures.send)
    signal.send(PersonalTransportCleanupFailure(
        resource=resource, reason=reason, elapsed_ms=elapsed_ms, budget_ms=250,
        correlation=CorrelatedFailureContext("a" * 32, "b" * 16),
    ))

    event, = failures.events
    assert event.kind is ApplicationFailureKind.PERSONAL_TRANSPORT_CLEANUP
    assert event.correlation == CorrelatedFailureContext("a" * 32, "b" * 16)
    assert dict(event.attributes) == {
        "event.name": "application.failure",
        "component": "personal_transport",
        "operation": "cleanup",
        "reason": "cleanup_failed",
        "outcome": "failure",
        "failure.origin": "internal",
        "cleanup.resource": resource,
        "cleanup.reason": reason,
        "cleanup.elapsed_ms": elapsed_ms,
        "cleanup.budget_ms": 250,
    }
    with pytest.raises(ValidationError, match="frozen"):
        event.kind = ApplicationFailureKind.AUDIT_SINK

    formatter = OpenTelemetryJsonFormatter("test")
    cleanup, fallback = [json.loads(formatter.format(record)) for record in caplog.records]
    assert cleanup["severity_text"] == severity
    assert cleanup["trace_id"] == "a" * 32
    assert cleanup["span_id"] == "b" * 16
    assert cleanup["attributes"] == {"logger.name": "umbod.application.failure", **dict(event.attributes)}
    assert fallback["attributes"]["reason"] == "receiver_failed"
    serialized = event.model_dump_json() + json.dumps([cleanup, fallback])
    assert "secret-token" not in serialized
    assert "private-receiver" not in serialized


@pytest.mark.parametrize("field", ["resource", "reason", "elapsed_ms", "budget_ms", "metadata"])
def test_cleanup_failure_rejects_unapproved_values(field: str) -> None:
    inputs: dict[str, Any] = {
        "resource": "sdk_client",
        "reason": "timeout",
        "elapsed_ms": 250,
        "budget_ms": 250,
        "correlation": NoFailureContext(),
    }
    inputs[field] = "https://private.example/secret-token"

    with pytest.raises(ValidationError):
        PersonalTransportCleanupFailure(**inputs)


def test_cleanup_failure_sanitizes_correlation_before_publication() -> None:
    event = PersonalTransportCleanupFailure(
        resource="http_bridge", reason="timeout", elapsed_ms=250, budget_ms=250,
        correlation=CorrelatedFailureContext("https://private.example", "secret-token"),
    )

    assert event.correlation == CorrelatedFailureContext("[omitted]", "[omitted]")
    assert "private" not in event.model_dump_json()
    assert "secret" not in event.model_dump_json()


def test_custom_receiver_failure_does_not_republish_or_block_subscribers(caplog: pytest.LogCaptureFixture) -> None:
    signal = create_application_failure_signal()
    failures = CapturingApplicationFailures()
    attempted: list[ApplicationFailure] = []

    def fail(event: ApplicationFailure) -> None:
        attempted.append(event)
        raise RuntimeError("secret-token")

    signal.connect("private-receiver", fail)
    signal.connect("capture", failures.send)

    report_application_failure(signal, ApplicationFailureKind.AUDIT_SINK, RuntimeError("secret"), NoFailureContext())

    assert len(attempted) == 1
    assert failures.events == attempted
    assert len(caplog.records) == 2
    payload = json.loads(OpenTelemetryJsonFormatter("test").format(caplog.records[-1]))
    assert payload["attributes"]["receiver.name"] == "unrecognized"
    assert payload["attributes"]["receiver.name_hash"] == sha256(b"private-receiver").hexdigest()
    serialized = json.dumps(payload)
    assert "private-receiver" not in serialized
    assert "secret" not in serialized
