import sys
from asyncio import CancelledError
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp_types import HEADER_MISMATCH
from mcp_types.version import KNOWN_PROTOCOL_VERSIONS
from pydantic import ValidationError
from starlette.requests import Request

from umbod.core.diagnostics import ApplicationFailure, PublishingSignalFailureHandler
from umbod.core.signals import Signal, SignalPublisher
from umbod.infrastructure import ServerCompatibility
from umbod.logging import LogSeverity, StructuredLogRecord, emit_structured_record
from umbod.proxies import PydanticModel, read_model_field

_HANDSHAKES = frozenset({"initialize", "server/discover"})
_METHODS = _HANDSHAKES | {"tools/list", "events/list", "events/subscribe", "events/unsubscribe"}
_ERROR_CODES = frozenset({-32700, -32600, -32601, -32602, -32603, HEADER_MISMATCH, -32015, -32023, -32024, -32027})
type Context = ServerRequestContext[object, Request]
type Details = tuple[tuple[str, bool | int | str], ...]


@dataclass(frozen=True, slots=True)
class ProtocolCompletion:
    method: str
    route: str
    protocol_version: str
    client_family: str
    outcome: str
    details: Details


def _log_completion(event: ProtocolCompletion) -> None:
    emit_structured_record(StructuredLogRecord(
        "MCP protocol request completed", LogSeverity.INFO, "mcp.protocol.completed",
        {
            "mcp.method": event.method,
            "mcp.route": event.route,
            "mcp.protocol.version": event.protocol_version,
            "mcp.client.family": event.client_family,
            "mcp.outcome": event.outcome,
            **dict(event.details),
        },
    ))


def create_protocol_signal(failures: SignalPublisher[ApplicationFailure]) -> Signal[ProtocolCompletion]:
    signal = Signal[ProtocolCompletion](PublishingSignalFailureHandler(failures))
    signal.connect("mcp.protocol.logging", _log_completion)
    return signal


def _version(version: object) -> str:
    if not version:
        return "absent"
    return version if isinstance(version, str) and version in KNOWN_PROTOCOL_VERSIONS else "unknown"


def _advertisement(capabilities: object) -> Details:
    if not isinstance(capabilities, (Mapping, PydanticModel)):
        return ()
    extensions = read_model_field(capabilities, "extensions")
    return (
        ("mcp.events.advertised", read_model_field(capabilities, "events") is not None),
        ("mcp.events.extension", isinstance(extensions, Mapping) and "io.modelcontextprotocol/events" in extensions),
        ("mcp.tools.advertised", read_model_field(capabilities, "tools") is not None),
    )


def _summary(method: str, result: object) -> Details:
    if method in _HANDSHAKES:
        return _advertisement(read_model_field(result, "capabilities"))
    if method == "tools/list" and isinstance(tools := read_model_field(result, "tools"), list):
        return (("mcp.tools.count", len(tools)),)
    if method != "events/list" or not isinstance(events := read_model_field(result, "events"), list):
        return ()
    count = ("mcp.events.count", len(events))
    webhooks = 0
    for event in events:
        delivery = read_model_field(event, "delivery")
        if not isinstance(delivery, list):
            return (count,)
        webhooks += "webhook" in delivery
    return (count, ("mcp.events.webhook_count", webhooks))


def _failure() -> tuple[str, Details]:
    error = sys.exception()
    if isinstance(error, MCPError):
        code = error.code if error.code in _ERROR_CODES else "other"
        return "rpc_error", (("mcp.rpc.error_code", code),)
    if isinstance(error, ValidationError):
        return "invalid_params", ()
    if isinstance(error, CancelledError):
        return "cancelled", ()
    return "error", ()


class ObserveProtocol:
    def __init__(
        self, observations: SignalPublisher[ProtocolCompletion], public_request: Callable[[Context], bool],
        compatibility: ServerCompatibility,
    ) -> None:
        self._compatibility = compatibility
        self._observations = observations
        self._public_request = public_request

    async def __call__(self, ctx: Context, call_next: CallNext) -> HandlerResult:
        if ctx.request_id is None or ctx.method not in _METHODS:
            return await call_next(ctx)
        route = "public" if self._public_request(ctx) else "proxy"
        decision = self._compatibility.resolve(ctx)
        result: object = ...
        try:
            result = await call_next(ctx)
            return result
        finally:
            version: object = ctx.protocol_version
            if result is ...:
                outcome, details = _failure()
            else:
                if ctx.method == "initialize":
                    version = read_model_field(result, "protocolVersion" if isinstance(result, Mapping) else "protocol_version")
                outcome, details = "success", _summary(ctx.method, result)
            details += (
                ("mcp.events.adapter", decision.adapter),
                ("mcp.events.selection_source", decision.source),
            )
            if decision.uses_original_catalogue:
                details += (("mcp.events.original_discovery", True),)
            self._observations.send(ProtocolCompletion(
                ctx.method, route, _version(version), decision.family, outcome, details,
            ))
