import json
from asyncio import CancelledError
from dataclasses import replace
from typing import Never
from unittest.mock import Mock

import pytest
from mcp.server.context import HandlerResult, ServerRequestContext
from mcp.server.session import ServerSession
from mcp.shared.exceptions import MCPError
from mcp_types import CLIENT_INFO_META_KEY, HEADER_MISMATCH, Implementation, InitializeResult, ServerCapabilities
from pydantic import ValidationError
from starlette.requests import Request

from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.hosting.logging.mcp import configure_mcp_logging
from umbod.infrastructure import ServerCompatibility, create_routed_events_compatibility
from umbod.logging import configure_server_logging, create_application_failure_signal
from umbod.mcp.http_transport import public_request
from umbod.mcp.logging.protocol import ObserveProtocol, ProtocolCompletion, create_protocol_signal

pytestmark = pytest.mark.asyncio
type Context = ServerRequestContext[object, Request]
_STATIC = (("mcp.events.adapter", "native"), ("mcp.events.selection_source", "static"))


def _context(method: str, agent: bytes = b"private-user-agent") -> Context:
    return ServerRequestContext(
        session=Mock(spec=ServerSession), lifespan_context=None, protocol_version="private-version",
        method=method, request_id=0, request=Request({
            "type": "http", "query_string": b"private-query",
            "headers": [(b"user-agent", agent), (b"authorization", b"Bearer private-token")],
        }),
        params={"clientInfo": {"name": "private-client"}, "_meta": {"private-meta": "private-data"}},
    )


@pytest.fixture
def facts() -> list[ProtocolCompletion]:
    return []


@pytest.fixture
def observe(facts: list[ProtocolCompletion]) -> ObserveProtocol:
    observations = create_protocol_signal(create_application_failure_signal())
    observations.connect("test.capture", facts.append)
    return ObserveProtocol(observations, public_request, ServerCompatibility())


@pytest.mark.parametrize(("result", "counts"), [
    ({"events": []}, {"mcp.events.count": 0, "mcp.events.webhook_count": 0}),
    ({"events": [{"delivery": ["push", "webhook"]}, {"delivery": ["poll"]}]},
     {"mcp.events.count": 2, "mcp.events.webhook_count": 1}),
    ({"events": [{"delivery": "private-shape"}]}, {"mcp.events.count": 1}),
    ({"events": "private-shape"}, {}),
    (None, {}),
])
async def test_page_summaries_only_report_available_counts(
    observe: ObserveProtocol, facts: list[ProtocolCompletion], result: HandlerResult, counts: dict[str, int],
) -> None:
    async def page(_: Context) -> HandlerResult:
        return result

    assert await observe(_context("events/list"), page) is result
    fact, = facts
    assert fact.outcome == "success"
    assert dict(fact.details) == {**counts, **dict(_STATIC)}


async def test_selected_request_publishes_only_marker_and_bounded_failure(facts: list[ProtocolCompletion]) -> None:
    observations = create_protocol_signal(create_application_failure_signal())
    observations.connect("test.capture", facts.append)
    compatibility = create_routed_events_compatibility((("claude", "original"),), lambda context: True)
    observe = ObserveProtocol(observations, public_request, compatibility)

    async def reject(_: Context) -> Never:
        raise MCPError(-32602, "private-message", {"cursor": "private-cursor"})

    with pytest.raises(MCPError, match="private-message"):
        await observe(replace(_context("events/list", b"Claude-Code/private-agent"), protocol_version="2026-07-28"), reject)
    assert facts == [ProtocolCompletion(
        "events/list", "public", "2026-07-28", "claude", "rpc_error",
        (("mcp.rpc.error_code", -32602), ("mcp.events.adapter", "original"),
         ("mcp.events.selection_source", "family"), ("mcp.events.original_discovery", True)),
    )]


async def test_initialize_uses_response_version_and_exact_client_name(
    observe: ObserveProtocol, facts: list[ProtocolCompletion],
) -> None:
    ctx = replace(_context("initialize"), params={"clientInfo": {"name": "cHaTgPt", "version": "private-client"}})
    result = InitializeResult(
        protocol_version="2025-11-25", capabilities=ServerCapabilities(),
        server_info=Implementation(name="private-name", version="private-version"),
    )

    async def initialize(_: Context) -> InitializeResult:
        return result

    assert await observe(ctx, initialize) is result
    fact, = facts
    assert fact.protocol_version == "2025-11-25"
    assert fact.client_family == "chatgpt"
    assert dict(fact.details) == {
        **dict(_STATIC), "mcp.events.advertised": False, "mcp.events.extension": False, "mcp.tools.advertised": False,
    }


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize(("agent", "name", "family"), [
    (b"Other/1.0 ChatGPT/1.0", "private-client", "chatgpt"),
    (b"OPENAI-MCP/1.0.0 (Codex)", "Codex", "openai_mcp"),
    (b"NotChatGPT/1.0", "ChatGPT", "chatgpt"),
    (b"NotChatGPT/1.0", "openai-mcp", "openai_mcp"),
    (b"not-openai-mcp ChatGPTBot", "ChatGPT-private", "unknown"),
])
async def test_only_exact_product_hints_reach_facts_and_info_stdout(
    observe: ObserveProtocol, facts: list[ProtocolCompletion], agent: bytes, name: str, family: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_mcp_logging("test", "INFO", configure_server_logging)
    ctx = replace(_context("events/subscribe", agent), request_id="private-id", params={
        "_meta": {CLIENT_INFO_META_KEY: {"name": name, "version": "private-client-version"}},
        "callback": "https://private-url", "secret": "private-secret", "arguments": {"private-key": "private-data"},
    })

    async def subscribe(_: Context) -> HandlerResult:
        return {"id": "private-subscription", "events": [{"name": "private-event"}]}

    await observe(ctx, subscribe)
    output = capsys.readouterr().out
    assert "private-" not in output + repr(facts)
    assert facts == [ProtocolCompletion("events/subscribe", "public", "unknown", family, "success", _STATIC)]
    record = json.loads(output)
    assert record["severity_text"] == "INFO"
    assert record["attributes"]["mcp.client.family"] == family
    assert record["attributes"]["mcp.events.adapter"] == "native"
    assert record["attributes"]["mcp.events.selection_source"] == "static"
    assert record["attributes"]["event.name"] == "mcp.protocol.completed"


@pytest.mark.parametrize(("method", "request_id"), [
    ("tools/list", None), ("tools/call", 0), ("events/poll", 0), ("private-method", 0),
])
async def test_excluded_dispatches_pass_through_unobserved(
    observe: ObserveProtocol, facts: list[ProtocolCompletion], method: str, request_id: int | None,
) -> None:
    ctx = replace(_context(method), request_id=request_id)
    calls: list[Context] = []

    async def handle(context: Context) -> None:
        calls.append(context)

    await observe(ctx, handle)
    assert calls == [ctx]
    assert not facts


@pytest.mark.parametrize(("code", "expected"), [
    (-32601, -32601), (-32602, -32602), (HEADER_MISMATCH, HEADER_MISMATCH),
    (-32015, -32015), (-32023, -32023), (-32024, -32024), (-32027, -32027), (-32025, "other"),
])
async def test_rpc_failure_only_publishes_bounded_error_code(
    observe: ObserveProtocol, facts: list[ProtocolCompletion], code: int, expected: int | str,
) -> None:
    error = MCPError(code, "private-message", {"private-key": "private-data"})

    async def reject(_: Context) -> Never:
        raise error

    with pytest.raises(MCPError) as caught:
        await observe(_context("events/list"), reject)
    assert caught.value is error
    assert facts == [ProtocolCompletion(
        "events/list", "public", "unknown", "unknown", "rpc_error", (("mcp.rpc.error_code", expected), *_STATIC),
    )]


@pytest.mark.usefixtures("isolated_logging")
@pytest.mark.parametrize("profile", ["standard", "concise", "raw"])
async def test_info_profiles_exclude_rpc_error_data(
    observe: ObserveProtocol, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    profile: str,
) -> None:
    monkeypatch.setenv("UMBOD_LOG_DETAIL_PROFILE", profile)
    configure_mcp_logging("test", "INFO", configure_server_logging)

    async def reject(_: Context) -> Never:
        raise MCPError(-32024, "private-message", {"private-key": "private-data"})

    with pytest.raises(MCPError):
        await observe(_context("events/subscribe"), reject)
    output = capsys.readouterr().out
    assert "private-" not in output
    record = json.loads(output)
    assert record["severity_text"] == "INFO"
    assert record["attributes"]["mcp.rpc.error_code"] == -32024


@pytest.mark.parametrize(("response", "outcome"), [
    ({"tools": [{"name": "private-tool"}]}, "success"),
    (ValidationError.from_exception_data("private-title", []), "invalid_params"),
    (CancelledError("private-cancellation"), "cancelled"),
    (RuntimeError("private-error"), "error"),
])
async def test_receiver_failure_preserves_dispatch_outcome_and_later_receivers(
    response: HandlerResult | BaseException, outcome: str,
) -> None:
    failures = create_application_failure_signal()
    reports: list[ApplicationFailure] = []
    failures.connect("test.reports", reports.append)
    observations = create_protocol_signal(failures)
    facts: list[ProtocolCompletion] = []

    def broken(_: ProtocolCompletion) -> Never:
        raise RuntimeError("private-receiver-error")

    observations.connect("test.broken", broken)
    observations.connect("test.capture", facts.append)
    observe = ObserveProtocol(observations, public_request, ServerCompatibility())

    async def handle(_: Context) -> HandlerResult:
        if isinstance(response, BaseException):
            raise response
        return response

    if isinstance(response, BaseException):
        with pytest.raises(type(response)) as caught:
            await observe(_context("tools/list"), handle)
        assert caught.value is response
    else:
        assert await observe(_context("tools/list"), handle) is response
    details = (("mcp.tools.count", 1),) if outcome == "success" else ()
    assert facts == [ProtocolCompletion("tools/list", "public", "unknown", "unknown", outcome, details + _STATIC)]
    report, = reports
    assert report.kind is ApplicationFailureKind.SIGNAL_RECEIVER
