import hmac
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_bytes
from time import monotonic_ns

from anyio import ClosedResourceError, WouldBlock
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp_types.version import KNOWN_PROTOCOL_VERSIONS
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from umbod.core.diagnostics import ApplicationFailure, PublishingSignalFailureHandler
from umbod.core.signals import Signal, SignalPublisher
from umbod.http_metadata import current_http_request_id
from umbod.log_adapters import HandledLog
from umbod.logging import LogSeverity, StructuredAttributeValue, StructuredLogRecord, emit_structured_record


@dataclass(frozen=True, slots=True)
class BodyDisconnect:
    request_id: str
    received_bytes: int
    elapsed_ns: int
    content_length: int | None
    session_hash: str
    client_hash: str
    protocol_version: str


_reported_request: ContextVar[str] = ContextVar("mcp_disconnect_request", default="")


def session_hash(session_id: str) -> str:
    if len(session_id) != 32 or not all(char in "0123456789abcdef" for char in session_id):
        return ""
    return sha256(session_id.encode()).hexdigest()


def _snapshot(scope: Scope, received: int, elapsed_ns: int, client_key: bytes) -> BodyDisconnect:
    headers = Headers(scope=scope)
    length = headers.get("content-length", "")
    version = headers.get("mcp-protocol-version", "")
    token = get_access_token()
    return BodyDisconnect(
        request_id=scope["umbod.request_id"], received_bytes=received, elapsed_ns=elapsed_ns,
        content_length=int(length) if len(length) <= 18 and length.isascii() and length.isdecimal() else None,
        session_hash=session_hash(headers.get("mcp-session-id", "")),
        client_hash=hmac.digest(client_key, token.client_id.encode(), "sha256").hex() if token and token.client_id else "",
        protocol_version=version if version in KNOWN_PROTOCOL_VERSIONS else "unknown" if version else "absent",
    )


def _attributes(event: BodyDisconnect) -> dict[str, StructuredAttributeValue]:
    attributes: dict[str, StructuredAttributeValue] = {
        "http.request.body.received_bytes": event.received_bytes,
        "http.server.duration_ms": event.elapsed_ns / 1_000_000,
        "mcp.protocol.version": event.protocol_version,
        "http.client.disconnect_observed": True,
    }
    if event.content_length is not None:
        attributes["http.request.content_length"] = event.content_length
    if event.session_hash:
        attributes["mcp.session.id_hash"] = event.session_hash
    if event.client_hash:
        attributes["mcp.client.id_hash"] = event.client_hash
    return attributes


def _record(attributes: dict[str, StructuredAttributeValue]) -> StructuredLogRecord:
    return StructuredLogRecord(
        "MCP POST client disconnected", LogSeverity.WARNING, "mcp.transport.client_disconnected",
        {"http.request.method": "POST", **attributes},
    )


def sdk_disconnect_record() -> StructuredLogRecord | HandledLog:
    if _reported_request.get() == current_http_request_id():
        return HandledLog.ALREADY_REPORTED
    return _record({})


def _log_disconnect(event: BodyDisconnect) -> None:
    emit_structured_record(_record(_attributes(event)))


def create_disconnect_signal(failures: SignalPublisher[ApplicationFailure]) -> Signal[BodyDisconnect]:
    signal = Signal[BodyDisconnect](PublishingSignalFailureHandler(failures))
    signal.connect("mcp.disconnect.logging", _log_disconnect)
    return signal


def _predecessor(error: BaseException) -> BaseException | None:
    if error.__cause__ is not None or error.__suppress_context__:
        return error.__cause__
    return error.__context__


def _follows_client_disconnect(error: ClosedResourceError) -> bool:
    previous = _predecessor(error)
    if previous is None and isinstance(error.__context__, WouldBlock):
        previous = error.__context__
    if isinstance(previous, WouldBlock):
        previous = _predecessor(previous)
    return isinstance(previous, ClientDisconnect)


class ObserveBodyDisconnect:
    def __init__(self, app: ASGIApp, disconnects: SignalPublisher[BodyDisconnect]) -> None:
        self._app = app
        self._disconnects = disconnects
        self._client_key = token_bytes(32)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] != "POST":
            await self._app(scope, receive, send)
            return
        started = monotonic_ns()
        received = 0
        reading = True
        token = _reported_request.set("")

        async def observe() -> Message:
            nonlocal reading, received
            message = await receive()
            if reading and message["type"] == "http.request":
                received += len(message.get("body", b""))
                reading = message.get("more_body", False)
            elif reading and message["type"] == "http.disconnect":
                reading = False
                event = _snapshot(scope, received, monotonic_ns() - started, self._client_key)
                self._disconnects.send(event)
                _reported_request.set(event.request_id)
            return message

        try:
            await self._app(scope, observe, send)
        except ClientDisconnect:
            if not _reported_request.get():
                raise
        except ClosedResourceError as error:
            if not _reported_request.get() or not _follows_client_disconnect(error):
                raise
        finally:
            _reported_request.reset(token)
