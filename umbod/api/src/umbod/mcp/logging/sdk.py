import logging

from starlette.requests import ClientDisconnect

from umbod.log_adapters import HandledLog, UnrecognizedLog
from umbod.logging import LogSeverity, StructuredLogRecord
from umbod.mcp.logging.disconnect import sdk_disconnect_record, session_hash


_TRANSPORT_EVENTS = {
    "Terminating session: None": StructuredLogRecord(
        "Stateless MCP transport closed", LogSeverity.DEBUG, "mcp.transport.closed", {"mcp.stateless": True},
    ),
    "Unexpected closure of read stream in message router": StructuredLogRecord(
        "MCP router read stream closed unexpectedly", LogSeverity.ERROR, "mcp.transport.stream_failed", {},
    ),
    "Error in message router": StructuredLogRecord(
        "MCP message router failed", LogSeverity.ERROR, "mcp.transport.router_failed", {},
    ),
}
_SSE_OPERATIONS = {
    "Error in SSE writer": "write",
    "SSE response error": "response",
    "Error in standalone SSE writer": "standalone_write",
    "Error in standalone SSE response": "standalone_response",
    "Error in replay sender": "replay_send",
    "Error in replay response": "replay_response",
    "Error replaying events": "replay",
}
_MANAGER_EVENTS = {
    "StreamableHTTP session manager started": StructuredLogRecord(
        "MCP session manager started", LogSeverity.INFO, "mcp.transport.started", {},
    ),
    "StreamableHTTP session manager shutting down": StructuredLogRecord(
        "MCP session manager shutting down", LogSeverity.INFO, "mcp.transport.stopping", {},
    ),
    "Stateless session crashed": StructuredLogRecord(
        "Stateless MCP session crashed", LogSeverity.ERROR, "mcp.session.crashed", {"mcp.stateless": True},
    ),
    "Refusing to open a new session: %d sessions are already open": StructuredLogRecord(
        "MCP session limit reached", LogSeverity.WARNING, "mcp.session.rejected", {"mcp.reason": "capacity"},
    ),
}
_OWNER_MISMATCH = "Rejecting request for session %s: credential does not match the one that created the session"
_UNKNOWN_SESSION = "Rejected request with unknown or expired session ID: "


def _session_attributes(session_id: str) -> dict[str, str]:
    digest = session_hash(session_id)
    return {"mcp.session.id_hash": digest} if digest else {}


def adapt_transport_log(record: logging.LogRecord) -> StructuredLogRecord | UnrecognizedLog | HandledLog:
    message = record.msg
    if type(message) is not str or record.args:
        return UnrecognizedLog.OMIT
    if message == "Error handling POST request":
        if record.exc_info and isinstance(record.exc_info[1], ClientDisconnect):
            return sdk_disconnect_record()
        return StructuredLogRecord(
            "MCP POST request failed", LogSeverity.ERROR, "mcp.transport.request_failed", {"http.request.method": "POST"},
        )
    if message in _TRANSPORT_EVENTS:
        return _TRANSPORT_EVENTS[message]
    if message in _SSE_OPERATIONS:
        return StructuredLogRecord(
            "MCP SSE operation failed", LogSeverity.ERROR, "mcp.transport.sse_failed",
            {"mcp.sse.operation": _SSE_OPERATIONS[message]},
        )
    if message.startswith("Terminating session: "):
        attributes = _session_attributes(message.removeprefix("Terminating session: "))
        if attributes:
            return StructuredLogRecord("MCP session terminated", LogSeverity.INFO, "mcp.session.terminated", attributes)
    return UnrecognizedLog.OMIT


def adapt_session_manager_log(record: logging.LogRecord) -> StructuredLogRecord | UnrecognizedLog:
    message = record.msg
    if type(message) is not str:
        return UnrecognizedLog.OMIT
    if message in _MANAGER_EVENTS:
        return _MANAGER_EVENTS[message]
    if message == _OWNER_MISMATCH:
        session_id = record.args[0] if isinstance(record.args, tuple) and len(record.args) == 1 else ""
        return _rejected_session("owner_mismatch", session_id if type(session_id) is str else "")
    if message.startswith(_UNKNOWN_SESSION):
        return _rejected_session("unknown_or_expired", message.removeprefix(_UNKNOWN_SESSION))
    return _session_event(message)


def _rejected_session(reason: str, session_id: str) -> StructuredLogRecord:
    return StructuredLogRecord(
        "MCP session rejected", LogSeverity.WARNING, "mcp.session.rejected",
        {"mcp.reason": reason, **_session_attributes(session_id)},
    )


def _session_event(message: str) -> StructuredLogRecord | UnrecognizedLog:
    match message.split(" "):
        case ["Created", "new", "transport", "with", "session", "ID:", session_id]:
            body, severity, event = "MCP session created", LogSeverity.INFO, "mcp.session.created"
        case ["Session", session_id, "idle", "timeout"]:
            body, severity, event = "MCP session expired", LogSeverity.INFO, "mcp.session.expired"
        case ["Session", session_id, "crashed"]:
            body, severity, event = "MCP session crashed", LogSeverity.ERROR, "mcp.session.crashed"
        case _:
            return UnrecognizedLog.OMIT
    attributes = _session_attributes(session_id)
    if not attributes:
        return UnrecognizedLog.OMIT
    return StructuredLogRecord(body, severity, event, attributes)
