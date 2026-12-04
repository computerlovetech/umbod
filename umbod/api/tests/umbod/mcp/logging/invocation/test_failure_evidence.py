import json
import logging
from dataclasses import replace
from io import StringIO

import pytest
from pydantic import SecretStr

from umbod.core.invocation.diagnostics import InvocationFailureDiagnostic, NoInvocationFailureDiagnostic
from umbod.core.invocation.failure_evidence import (
    InvocationExceptionEvidence,
    InvocationFailureOrigin,
    InvocationReturnedFailure,
    exception_evidence,
)
from umbod.logging import OpenTelemetryJsonFormatter
from umbod.mcp.signals.events import (
    McpInteractionType,
    McpInvocationActor,
    McpInvocationCorrelation,
    McpToolIdentity,
    McpToolInvocationFailed,
    McpToolInvocationFailureCategory,
    McpToolInvocationStarted,
)
from umbod.mcp.logging.invocation.formatting import StructuredMcpToolInvocationLogFormatter
from umbod.mcp.logging.invocation.sink import McpToolInvocationLogSink, StdoutMcpToolInvocationLogSink


@pytest.fixture
def failed_invocation() -> McpToolInvocationFailed:
    return McpToolInvocationFailed(
        started=McpToolInvocationStarted(
            interaction_type=McpInteractionType.TOOL_INVOCATION,
            tool=McpToolIdentity("example_tool", "example", "operation"),
            actor=McpInvocationActor(),
            started_at_unix_nano=1,
            correlation=McpInvocationCorrelation("trace", "span"),
        ),
        duration_ms=1.0,
        failure_category=McpToolInvocationFailureCategory.CONNECTOR_ERROR,
    )


def _exception_with_sensitive_chain() -> BaseException:
    credential = SecretStr("unwrapped-credential-sentinel")
    try:
        try:
            raise ValueError(credential.get_secret_value())
        except ValueError as error:
            raise RuntimeError("downstream-body-sentinel") from error
    except RuntimeError as error:
        return error


def _export(event: McpToolInvocationFailed) -> dict[str, object]:
    output = StringIO()
    sink: McpToolInvocationLogSink = StdoutMcpToolInvocationLogSink(
        StructuredMcpToolInvocationLogFormatter(), output
    )
    sink.record_invocation_completed(event)
    lines = output.getvalue().splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


@pytest.mark.parametrize("origin", list(InvocationFailureOrigin))
def test_completion_exports_safe_exception_chain_and_origin(
    failed_invocation: McpToolInvocationFailed, origin: InvocationFailureOrigin
) -> None:
    evidence = exception_evidence(_exception_with_sensitive_chain(), origin)

    record = _export(replace(failed_invocation, evidence=evidence))

    attributes = record["attributes"]
    assert attributes["mcp.failure.origin"] == origin.value
    assert attributes["exception.type"] == "RuntimeError"
    stacktrace = attributes["exception.stacktrace"]
    assert "ValueError" in stacktrace
    assert "RuntimeError" in stacktrace
    assert "_exception_with_sensitive_chain" in stacktrace
    assert "direct cause" in stacktrace
    assert "unwrapped-credential-sentinel" not in json.dumps(record)
    assert "downstream-body-sentinel" not in json.dumps(record)
    assert "get_secret_value" not in stacktrace
    assert "credential =" not in stacktrace
    assert record["trace_id"] == "trace"
    assert record["span_id"] == "span"
    assert attributes["event.name"] == "mcp.invocation.completed"
    assert "request.id" not in attributes


def test_returned_error_has_origin_without_invented_traceback(
    failed_invocation: McpToolInvocationFailed,
) -> None:
    record = _export(replace(
        failed_invocation,
        evidence=InvocationReturnedFailure(InvocationFailureOrigin.MCP),
    ))

    assert record["attributes"]["mcp.failure.origin"] == "downstream_mcp"
    assert "exception.stacktrace" not in record["attributes"]
    assert "exception.type" not in record["attributes"]


def test_exception_group_exports_safe_nested_types(
    failed_invocation: McpToolInvocationFailed,
) -> None:
    error = ExceptionGroup("group-secret-sentinel", [
        _exception_with_sensitive_chain(), OSError("transport-secret-sentinel"),
    ])
    record = _export(replace(
        failed_invocation,
        evidence=exception_evidence(error, InvocationFailureOrigin.INTERNAL),
    ))

    stacktrace = record["attributes"]["exception.stacktrace"]
    assert "ExceptionGroup" in stacktrace
    assert "OSError" in stacktrace
    assert "ValueError" in stacktrace
    assert "sentinel" not in json.dumps(record)


@pytest.mark.parametrize(
    ("diagnostic", "expected_attributes"),
    [
        (NoInvocationFailureDiagnostic(), {}),
        (InvocationFailureDiagnostic(execution_mode="personal", stage="runtime", reason="runtime_failure"), {
            "mcp.failure.stage": "runtime",
            "mcp.failure.reason": "runtime_failure",
            "mcp.execution_mode": "personal",
            "mcp.downstream.response_received": False,
        }),
    ],
)
def test_diagnostic_state_preserves_field_omission_and_severity(
    failed_invocation: McpToolInvocationFailed,
    diagnostic: InvocationFailureDiagnostic | NoInvocationFailureDiagnostic,
    expected_attributes: dict[str, object],
) -> None:
    record = _export(replace(failed_invocation, diagnostic=diagnostic))
    attributes = record["attributes"]
    diagnostic_keys = {"mcp.failure.stage", "mcp.failure.reason", "mcp.execution_mode", "mcp.downstream.response_received"}
    assert {key: attributes[key] for key in diagnostic_keys if key in attributes} == expected_attributes
    assert record["severity_text"] == "ERROR"
    assert "mcp.downstream.http.status_code" not in attributes


@pytest.mark.parametrize(("category", "severity_text", "severity_number"), [
    (McpToolInvocationFailureCategory.VALIDATION, "WARNING", 13),
    (McpToolInvocationFailureCategory.AUTHORIZATION, "WARNING", 13),
    (McpToolInvocationFailureCategory.TOOL_ERROR, "WARNING", 13),
    (McpToolInvocationFailureCategory.CONNECTOR_ERROR, "ERROR", 17),
    (McpToolInvocationFailureCategory.UNEXPECTED_ERROR, "ERROR", 17),
])
def test_failed_invocations_keep_their_legacy_severity(
    failed_invocation: McpToolInvocationFailed, category: McpToolInvocationFailureCategory,
    severity_text: str, severity_number: int,
) -> None:
    record = _export(replace(failed_invocation, failure_category=category))

    assert record["severity_text"] == severity_text
    assert record["severity_number"] == severity_number


def test_default_and_explicit_stream_invocation_logs_have_the_same_wire_fields(
    failed_invocation: McpToolInvocationFailed, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR):
        sink = StdoutMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter())
        sink.record_invocation_completed(failed_invocation)

    assert len(caplog.records) == 1
    shared = json.loads(OpenTelemetryJsonFormatter("umbod").format(caplog.records[0]))
    explicit = _export(failed_invocation)
    generated_fields = {"timestamp", "observed_timestamp"}
    assert {key: value for key, value in shared.items() if key not in generated_fields} == {
        key: value for key, value in explicit.items() if key not in generated_fields
    }


def test_root_threshold_filters_default_but_not_explicit_stream_invocation_logs(
    failed_invocation: McpToolInvocationFailed, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.CRITICAL):
        sink = StdoutMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter())
        sink.record_invocation_completed(failed_invocation)
        explicit = _export(failed_invocation)

    assert caplog.records == []
    assert explicit["severity_text"] == "ERROR"


def test_exception_snapshot_does_not_retain_live_exception() -> None:
    evidence = exception_evidence(_exception_with_sensitive_chain(), InvocationFailureOrigin.INTERNAL)

    assert isinstance(evidence, InvocationExceptionEvidence)
    assert set(vars(evidence)) == {"origin", "exception_type", "stacktrace"}
    assert isinstance(evidence.stacktrace, str)
