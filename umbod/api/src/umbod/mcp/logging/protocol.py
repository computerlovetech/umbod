import sys
from asyncio import CancelledError
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp_types import CLIENT_INFO_META_KEY, HEADER_MISMATCH
from mcp_types.version import KNOWN_PROTOCOL_VERSIONS
from pydantic import ValidationError
from starlette.requests import Request

from umbod.core.diagnostics import ApplicationFailure, PublishingSignalFailureHandler
from umbod.core.signals import Signal, SignalPublisher
from umbod.logging import LogSeverity, StructuredLogRecord, emit_structured_record
from umbod.proxies import PydanticModel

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


def _field(value: object, key: str) -> object:
    if isinstance(value, Mapping):
        return value.get(key)
    if isinstance(value, PydanticModel):
        return vars(value).get(key, (value.model_extra or {}).get(key))
    return None


def _client_family(ctx: Context) -> str:
    agent = ctx.request.headers.get("user-agent", "") if ctx.request is not None else ""
    products = {token.partition("/")[0].lower() for token in agent.split()}
    if ctx.method == "initialize":
        info = _field(ctx.params, "clientInfo")
    else:
        info = _field(_field(ctx.params, "_meta"), CLIENT_INFO_META_KEY)
    name = _field(info, "name")
    if isinstance(name, str):
        products.add(name.lower())
    if "chatgpt" in products:
        return "chatgpt"
    return "openai_mcp" if "openai-mcp" in products else "unknown"


def _version(version: object) -> str:
    if not version:
        return "absent"
    return version if isinstance(version, str) and version in KNOWN_PROTOCOL_VERSIONS else "unknown"


def _advertisement(capabilities: object) -> Details:
    if not isinstance(capabilities, (Mapping, PydanticModel)):
        return ()
    extensions = _field(capabilities, "extensions")
    return (
        ("mcp.events.advertised", _field(capabilities, "events") is not None),
        ("mcp.events.extension", isinstance(extensions, Mapping) and "io.modelcontextprotocol/events" in extensions),
        ("mcp.tools.advertised", _field(capabilities, "tools") is not None),
    )


def _summary(method: str, result: object) -> Details:
    if method in _HANDSHAKES:
        return _advertisement(_field(result, "capabilities"))
    if method == "tools/list" and isinstance(tools := _field(result, "tools"), list):
        return (("mcp.tools.count", len(tools)),)
    if method != "events/list" or not isinstance(events := _field(result, "events"), list):
        return ()
    count = ("mcp.events.count", len(events))
    webhooks = 0
    for event in events:
        delivery = _field(event, "delivery")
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
        original_discovery: Callable[[Context], bool],
    ) -> None:
        self._original_discovery = original_discovery
        self._observations = observations
        self._public_request = public_request

    async def __call__(self, ctx: Context, call_next: CallNext) -> HandlerResult:
        if ctx.request_id is None or ctx.method not in _METHODS:
            return await call_next(ctx)
        route = "public" if self._public_request(ctx) else "proxy"
        family = _client_family(ctx)
        original = self._original_discovery(ctx)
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
                    version = _field(result, "protocolVersion" if isinstance(result, Mapping) else "protocol_version")
                outcome, details = "success", _summary(ctx.method, result)
            if original:
                details += (("mcp.events.original_discovery", True),)
            self._observations.send(ProtocolCompletion(ctx.method, route, _version(version), family, outcome, details))
