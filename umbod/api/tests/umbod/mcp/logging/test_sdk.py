import json
import logging
from hashlib import sha256

import pytest
from mcp.server import Server
from mcp.server.streamable_http import StreamableHTTPServerTransport
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.requests import ClientDisconnect

from umbod.logging import configure_server_logging
from umbod.mcp.logging.sdk import adapt_session_manager_log, adapt_transport_log

pytestmark = pytest.mark.usefixtures("isolated_logging")
_TRANSPORT = "mcp.server.streamable_http"
_MANAGER = "mcp.server.streamable_http_manager"
_SESSION = "ab12" * 8


def _configure(level: str) -> None:
    configure_server_logging("test", level, adapters={
        _TRANSPORT: adapt_transport_log,
        _MANAGER: adapt_session_manager_log,
    })


@pytest.mark.anyio
async def test_sdk_manager_reports_lifecycle_events(capsys: pytest.CaptureFixture[str]) -> None:
    _configure("INFO")
    manager = StreamableHTTPSessionManager(Server("test"))
    async with manager.run():
        started = json.loads(capsys.readouterr().out)
        assert started["attributes"]["event.name"] == "mcp.transport.started"
    stopping = json.loads(capsys.readouterr().out)
    assert stopping["attributes"]["event.name"] == "mcp.transport.stopping"


@pytest.mark.anyio
async def test_sdk_stateless_cleanup_is_debug_only(capsys: pytest.CaptureFixture[str]) -> None:
    _configure("INFO")
    await StreamableHTTPServerTransport(None).terminate()
    assert capsys.readouterr().out == ""

    _configure("DEBUG")
    await StreamableHTTPServerTransport(None).terminate()
    payload = json.loads(capsys.readouterr().out)
    assert payload["severity_text"] == "DEBUG"
    assert payload["attributes"]["event.name"] == "mcp.transport.closed"
    assert payload["attributes"]["mcp.stateless"] is True


@pytest.mark.anyio
@pytest.mark.parametrize("profile", ["standard", "concise", "raw"])
async def test_sdk_session_lifecycle_correlates_by_hash_only(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, profile: str,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", profile)
    _configure("INFO")
    manager = logging.getLogger(_MANAGER)
    manager.info(f"Created new transport with session ID: {_SESSION}")
    manager.info(f"Session {_SESSION} idle timeout")
    manager.error(f"Session {_SESSION} crashed")
    await StreamableHTTPServerTransport(_SESSION).terminate()

    output = capsys.readouterr().out
    assert _SESSION not in output
    events = [json.loads(line)["attributes"] for line in output.splitlines()]
    assert [event["event.name"] for event in events] == [
        "mcp.session.created", "mcp.session.expired", "mcp.session.crashed", "mcp.session.terminated",
    ]
    assert {event["mcp.session.id_hash"] for event in events} == {sha256(_SESSION.encode()).hexdigest()}


@pytest.mark.parametrize(("logger", "message", "event"), [
    (_TRANSPORT, "Error handling POST request", "mcp.transport.request_failed"),
    (_TRANSPORT, "Error in SSE writer", "mcp.transport.sse_failed"),
    (_TRANSPORT, "Error replaying events", "mcp.transport.sse_failed"),
    (_TRANSPORT, "Unexpected closure of read stream in message router", "mcp.transport.stream_failed"),
    (_TRANSPORT, "Error in message router", "mcp.transport.router_failed"),
    (_MANAGER, "Stateless session crashed", "mcp.session.crashed"),
])
def test_sdk_failures_preserve_exception_evidence_without_exception_messages(
    capsys: pytest.CaptureFixture[str], logger: str, message: str, event: str,
) -> None:
    _configure("INFO")
    try:
        raise ValueError("private-payload")
    except ValueError:
        logging.getLogger(logger).exception(message)

    output = capsys.readouterr().out
    assert "private-payload" not in output
    payload = json.loads(output)
    assert payload["severity_text"] == "ERROR"
    assert payload["attributes"]["event.name"] == event
    assert payload["attributes"]["exception.type"].endswith("ValueError")
    assert payload["attributes"]["exception.stacktrace"]


def test_sdk_disconnect_without_an_observation_still_warns(capsys: pytest.CaptureFixture[str]) -> None:
    _configure("INFO")
    try:
        raise ClientDisconnect("private-message")
    except ClientDisconnect:
        logging.getLogger(_TRANSPORT).exception("Error handling POST request")

    output = capsys.readouterr().out
    assert "private-message" not in output
    payload = json.loads(output)
    assert payload["severity_text"] == "WARNING"
    assert payload["attributes"]["event.name"] == "mcp.transport.client_disconnected"
    assert "http.request.body.received_bytes" not in payload["attributes"]


def test_rejections_do_not_echo_untrusted_identifiers(capsys: pytest.CaptureFixture[str]) -> None:
    _configure("INFO")
    manager = logging.getLogger(_MANAGER)
    manager.info("Rejected request with unknown or expired session ID: private-value")
    manager.warning(
        "Rejecting request for session %s: credential does not match the one that created the session", _SESSION,
    )
    manager.warning("Refusing to open a new session: %d sessions are already open", 10)

    output = capsys.readouterr().out
    assert "private-value" not in output and _SESSION not in output
    events = [json.loads(line) for line in output.splitlines()]
    assert {event["severity_text"] for event in events} == {"WARNING"}
    attributes = [event["attributes"] for event in events]
    assert {item["event.name"] for item in attributes} == {"mcp.session.rejected"}
    assert [item["mcp.reason"] for item in attributes] == ["unknown_or_expired", "owner_mismatch", "capacity"]
    assert "mcp.session.id_hash" not in attributes[0]
    assert attributes[1]["mcp.session.id_hash"] == sha256(_SESSION.encode()).hexdigest()


def test_unrecognized_messages_remain_restricted_in_raw(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", "raw")
    _configure("INFO")
    logging.getLogger(_TRANSPORT).info("Terminating session: private-value")
    logging.getLogger(_MANAGER).info("Session private-value crashed")
    logging.getLogger(_MANAGER).info("Future SDK message %s", "private-value")

    output = capsys.readouterr().out
    assert "private-value" not in output
    assert [json.loads(line)["body"] for line in output.splitlines()] == ["Log message omitted"] * 3
