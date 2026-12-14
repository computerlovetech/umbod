import io
import json
import logging

import pytest
from fastmcp.client.logging import LogMessage, default_log_handler

from umbod.core.connectors.downstream_mcp.discovery_evidence import (
    DiscoveryDeadlineEvidence,
    DiscoveryFailureEvidence,
    DiscoveryHttpResponseEvidence,
    discovery_exception_evidence,
)
from umbod.core.diagnostics import (
    ApplicationFailure,
    ApplicationFailureKind,
    CorrelatedFailureContext,
    NoFailureContext,
    report_application_failure,
)
from umbod.core.diagnostics.discovery import downstream_discovery_failure
from umbod.log_adapters import UnrecognizedLog
from umbod.logging import (
    LogSeverity, OpenTelemetryJsonFormatter, StructuredLogRecord, configure_local_server_logging,
    configure_logging, configure_server_logging, create_application_failure_signal,
)


def _dependency_event(record: logging.LogRecord) -> StructuredLogRecord | UnrecognizedLog:
    if record.msg == "failed":
        raise ValueError("private-error")
    if record.msg != "connected: %s":
        return UnrecognizedLog.OMIT
    return StructuredLogRecord(
        body="Connected", severity=LogSeverity.INFO, event_name="dependency.connected",
        attributes={"transport": "http", "authorization": "private-token"},
    )


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize("profile", ["standard", "concise", "raw"])
def test_adapter_projects_only_approved_fields_without_changing_other_handlers(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, profile: str,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", profile)
    configure_server_logging("test", "INFO", adapters={"mcp.server.streamable_http": _dependency_event})
    other_output = io.StringIO()
    logging.getLogger().addHandler(logging.StreamHandler(other_output))

    logging.getLogger("mcp.server.streamable_http").warning(
        "connected: %s", "private-session", extra={"structured_attributes": {"source": "private-extra"}},
    )

    output = capsys.readouterr().out
    assert "private" not in output
    payload = json.loads(output)
    assert payload["body"] == "Connected"
    assert payload["severity_text"] == "INFO"
    assert payload["attributes"] == {
        "logger.name": "mcp.server.streamable_http", "event.name": "dependency.connected",
        "transport": "http", "logging.metadata.omitted": True,
    }
    assert other_output.getvalue() == "connected: private-session\n"


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize("message", ["private-unknown", "failed"])
def test_registered_adapter_fails_closed_even_in_raw(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, message: str,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    configure_logging("test", "INFO", adapters={"dependency": _dependency_event})

    logging.getLogger("dependency").warning(message)

    output = capsys.readouterr()
    assert "private" not in output.out
    assert not output.err
    assert json.loads(output.out)["body"] == "Log message omitted"


@pytest.mark.usefixtures("isolated_logging")
def test_local_threshold_uses_adapted_severity_for_records_emitted_by_dependency(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = logging.getLogger("dependency")
    monkeypatch.setattr(source, "level", logging.DEBUG)
    configure_local_server_logging("test", "INFO", adapters={"dependency": _dependency_event})

    source.debug("connected: %s", "id")

    assert json.loads(capsys.readouterr().out)["severity_text"] == "INFO"


@pytest.mark.usefixtures("isolated_logging")
def test_adapter_threshold_exact_matching_and_reconfiguration(capsys: pytest.CaptureFixture[str]) -> None:
    configure_local_server_logging("test", "WARNING", adapters={"dependency": _dependency_event})
    logging.getLogger("dependency").warning("connected: %s", "id")
    assert not capsys.readouterr().out

    configure_server_logging("test", "INFO", adapters={"dependency": _dependency_event})
    logging.getLogger("dependency.child").warning("connected: %s", "id")
    configure_server_logging("test", "INFO")
    logging.getLogger("dependency").warning("connected: %s", "id")

    assert [json.loads(line)["body"] for line in capsys.readouterr().out.splitlines()] == [
        "Log message omitted", "Log message omitted",
    ]


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize("name", ["", "root", "umbod", "umbod.structured"])
def test_adapters_cannot_replace_application_logging(name: str) -> None:
    with pytest.raises(ValueError, match="external logger"):
        configure_server_logging("test", "INFO", adapters={name: _dependency_event})


@pytest.fixture
def discovery_failure() -> ApplicationFailure:
    try:
        raise OSError("private-exception-message")
    except OSError as error:
        evidence = DiscoveryFailureEvidence(
            reason="downstream_http_error", stage="initialize", elapsed_ms=47,
            details=(
                discovery_exception_evidence(error),
                DiscoveryDeadlineEvidence(timeout_ms=3000),
                DiscoveryHttpResponseEvidence(status_code=502),
            ),
        )
    failure = downstream_discovery_failure("private-connector", evidence.reason, evidence, 2, 47)
    return failure.model_copy(update={"correlation": CorrelatedFailureContext("a" * 32, "b" * 16)})


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
def test_concise_stdout_removes_only_discovery_stacktrace_without_mutating_other_writers(
    capsys: pytest.CaptureFixture[str], discovery_failure: ApplicationFailure, monkeypatch: pytest.MonkeyPatch, level: str,
) -> None:
    other_output = io.StringIO()
    other_writer = logging.StreamHandler(other_output)
    other_writer.setFormatter(OpenTelemetryJsonFormatter("test"))
    signal = create_application_failure_signal()

    configure_server_logging("test", level)
    logging.getLogger().addHandler(other_writer)
    signal.send(discovery_failure)
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "concise")
    configure_server_logging("test", level)
    signal.send(discovery_failure)
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "standard")
    configure_server_logging("test", level)
    signal.send(discovery_failure)

    output = capsys.readouterr().out
    standard, concise, restored = map(json.loads, output.splitlines())
    for payload in (standard, concise, restored):
        del payload["timestamp"], payload["observed_timestamp"]
    assert standard == restored
    assert standard["severity_text"] == "WARNING"
    assert standard["severity_number"] == 13
    assert standard["trace_id"] == "a" * 32
    assert standard["span_id"] == "b" * 16
    assert "discovery_failure" in standard["attributes"].pop("exception.stacktrace")
    assert concise == standard
    attributes = concise["attributes"]
    assert attributes["event.name"] == "application.failure"
    assert attributes["discovery.reason"] == "downstream_http_error"
    assert attributes["discovery.stage"] == "initialize"
    assert attributes["discovery.elapsed_ms"] == 47
    assert attributes["discovery.timeout_ms"] == 3000
    assert attributes["discovery.downstream.http.status_code"] == 502
    assert attributes["failure_count"] == 2
    assert attributes["exception.type"] == "OSError"
    assert "connector.id_hash" in attributes
    assert "private-" not in output
    other_records = list(map(json.loads, other_output.getvalue().splitlines()))
    assert len(other_records) == 3
    assert all("exception.stacktrace" in record["attributes"] for record in other_records)


@pytest.mark.usefixtures("isolated_logging")
def test_concise_stdout_leaves_other_application_failure_frames_intact(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "concise")
    configure_server_logging("test", "INFO")
    try:
        raise RuntimeError("private-exception-message")
    except RuntimeError as error:
        report_application_failure(
            create_application_failure_signal(), ApplicationFailureKind.DOWNSTREAM_DISCOVERY_TASK_EXIT,
            error, NoFailureContext(),
        )

    payload = json.loads(capsys.readouterr().out)
    assert payload["attributes"]["operation"] == "periodic_discovery"
    assert "exception.stacktrace" in payload["attributes"]


@pytest.mark.usefixtures("isolated_logging")
def test_concise_stdout_does_not_override_warning_threshold(
    capsys: pytest.CaptureFixture[str], discovery_failure: ApplicationFailure, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "concise")
    configure_server_logging("test", "ERROR")

    create_application_failure_signal().send(discovery_failure)

    assert capsys.readouterr().out == ""


@pytest.mark.usefixtures("isolated_logging")
def test_unregistered_auth_logger_never_renders_known_messages_in_raw(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    configure_server_logging("test", "INFO")
    logging.getLogger("fastmcp.server.auth.oauth_proxy.proxy").error("IdP token exchange failed: %s", "private-value")

    output = capsys.readouterr().out
    assert "private-value" not in output
    assert json.loads(output)["body"] == "Log message omitted"


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize(
    "logger_name",
    [
        "fastmcp.client.oauth_callback", "fastmcp.client.from_server", "fastmcp.client.logging",
        "mcp.client.auth.oauth2", "mcp.server.streamable_http_manager",
        "httpcore", "httpcore2", "httpx", "httpx2", "aiobotocore.endpoint", "botocore.auth",
    ],
)
def test_raw_does_not_render_unapproved_auth_or_transport_messages(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, logger_name: str,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    configure_server_logging("test", "DEBUG")

    logging.getLogger(logger_name).warning("Detail: %s", "private-value")

    output = capsys.readouterr().out
    assert "private-value" not in output
    assert json.loads(output)["body"] == "Log message omitted"


@pytest.mark.anyio
@pytest.mark.usefixtures("isolated_logging")
async def test_raw_does_not_export_downstream_mcp_log_payloads(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    configure_server_logging("test", "INFO")

    await default_log_handler(LogMessage(level="error", logger="private-logger", data="private-payload"))

    output = capsys.readouterr().out
    assert "private-" not in output
    assert json.loads(output)["body"] == "Log message omitted"


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize(
    "message",
    [
        "GET /auth/callback?code=private-value",
        "GET /auth/callback?state=private-value",
        "Credential umbod_pat_v1_private-value",
        "Credential umbod_agent_v1_private-value",
        "Credential eyJfake.private-value.signature",
        "Authorization: Bearer private-value",
        "Request cookies {'Set-Cookie': 'session=private-value'}",
        "Request JSON {'client_secret': 'private-value'}",
        "Request header X-Umbod-Upload-Token: private-value",
        "http.request.header.authorization=private-value",
        "Connecting to https://user:private-value@example.test",
        "Redirect to https://example.test/next?opaque=private-value",
    ],
)
def test_raw_omits_messages_with_recognizable_credential_fields(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, message: str,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    configure_server_logging("test", "INFO")

    logging.getLogger("third_party").info("%s", message)

    output = capsys.readouterr().out
    assert "private-value" not in output
    assert json.loads(output)["body"] == "[sensitive data omitted]"


@pytest.mark.usefixtures("isolated_logging")
def test_raw_keeps_ordinary_formatted_logs_and_omits_nested_credential_fields(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    configure_server_logging("test", "INFO")

    logging.getLogger("umbod.test").info(
        "Completed %d items", 3,
        extra={
            "request": {"access_token": "private-value", "status": 200},
            "http.request.header.authorization": "private-value",
        },
    )

    output = capsys.readouterr().out
    assert "private-value" not in output
    payload = json.loads(output)
    assert payload["body"] == "Completed 3 items"
    assert payload["attributes"]["request"]["status"] == 200


@pytest.mark.usefixtures("isolated_logging")
def test_logging_rejects_an_unknown_profile_without_echoing_its_value(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "private-config-value")

    with pytest.raises(ValueError, match=r"^UMBOD_LOG_DETAIL_PROFILE must be standard, concise, or raw$"):
        configure_server_logging("test", "INFO")

    assert capsys.readouterr().out == ""
