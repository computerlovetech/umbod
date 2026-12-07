import io
import json
import logging
from collections.abc import Iterator

import pytest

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
from umbod.logging import OpenTelemetryJsonFormatter, configure_server_logging, create_application_failure_signal


@pytest.fixture
def isolated_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    root = logging.getLogger()
    root_level = root.level
    monkeypatch.setattr(root, "handlers", [])
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastmcp", "mcp"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "handlers", list(logger.handlers))
        monkeypatch.setattr(logger, "propagate", logger.propagate)
    monkeypatch.delenv("UMBOD_LOG_DETAIL_PROFILE", raising=False)
    try:
        yield
    finally:
        root.setLevel(root_level)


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
def test_logging_rejects_an_unknown_profile_without_echoing_its_value(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "private-config-value")

    with pytest.raises(ValueError, match=r"^UMBOD_LOG_DETAIL_PROFILE must be standard, concise, or raw$"):
        configure_server_logging("test", "INFO")

    assert capsys.readouterr().out == ""
