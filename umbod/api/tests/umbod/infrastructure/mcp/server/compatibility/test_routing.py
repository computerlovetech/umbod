from dataclasses import replace
from typing import cast

import pytest
from fastmcp_events.models import SubscribeEventsParams
from mcp.server.context import ServerRequestContext
from mcp.server.session import ServerSession
from mcp.shared.exceptions import MCPError
from mcp_types import CLIENT_INFO_META_KEY, Implementation, RequestParams
from starlette.requests import Request

from umbod.infrastructure import (
    DiscoveryAliases, ServerCompatibility, create_openai_events_compatibility, create_routed_events_compatibility,
)
from umbod.proxies import Model


type Context = ServerRequestContext[object, Request]


def _context(agent: bytes, query: bytes) -> Context:
    request = Request({"type": "http", "headers": [(b"user-agent", agent)], "query_string": query})
    return ServerRequestContext(
        session=cast(ServerSession, object()), lifespan_context={}, protocol_version="2026-07-28",
        method="server/discover", request=request,
    )


@pytest.mark.parametrize(("agent", "info", "family"), [
    (b"Claude/2 openAI-MCP/1", {"name": "ChatGPT"}, "chatgpt"),
    (b"CHATGPT/1", {"name": "openai-mcp"}, "chatgpt"),
    (b"Other/1\tOpenAI-MCP/1", {"name": "Claude"}, "openai_mcp"),
    (b"Claude-Code/1", {"name": "OPENAI-MCP"}, "openai_mcp"),
    (b"CLAUDE/1", "ChatGPT", "claude"),
    (b"Claude-Code", {"name": ["chatgpt"]}, "claude"),
    (b"", {"name": "CLAUDE-DESKTOP"}, "claude"),
    (b"notchatgpt/1 openai_mcp claude-cli", {"name": "chatgpt/1"}, "unknown"),
    (b"", {"name": " claude "}, "unknown"),
    (b"", {}, "unknown"),
])
def test_exact_products_and_current_metadata_determine_family(agent: bytes, info: object, family: str) -> None:
    params = {"_meta": {CLIENT_INFO_META_KEY: info}, "clientInfo": {"name": "ChatGPT"}}
    ctx = replace(_context(agent, b""), params=params)
    assert ServerCompatibility().resolve(ctx).family == family


def test_metadata_model_extras_and_declared_fields_identify_client() -> None:
    class Metadata(Model, extra="allow"):
        pass

    info = Implementation(name="Claude-Code", version="private")
    meta = Metadata.model_validate({CLIENT_INFO_META_KEY: info})
    ctx = replace(_context(b"", b""), params={"_meta": meta})
    assert ServerCompatibility().resolve(ctx).family == "claude"


def test_query_cannot_override_empty_mapping() -> None:
    plan = create_routed_events_compatibility((), lambda ctx: True)
    decision = plan.resolve(_context(b"ChatGPT", b"event_discovery=original"))
    assert (decision.adapter, decision.source) == ("native", "default")


@pytest.mark.parametrize(("eligible", "version"), [(False, "2026-07-28"), (True, "unknown")])
def test_ineligible_requests_cannot_activate_mapping(eligible: bool, version: str) -> None:
    plan = create_routed_events_compatibility((("chatgpt", "openai"),), lambda ctx: eligible)
    decision = plan.resolve(replace(_context(b"ChatGPT", b""), protocol_version=version))
    assert (decision.adapter, decision.source) == ("native", "default")


@pytest.mark.parametrize(("method", "version"), [("initialize", ""), ("events/list", "2025-11-25")])
def test_legacy_requests_ignore_mapping(method: str, version: str) -> None:
    plan = create_routed_events_compatibility((("chatgpt", "native"),), lambda ctx: True)
    ctx = replace(
        _context(b"Claude", b""), method=method, protocol_version=version,
        params={"clientInfo": {"name": "ChatGPT"}},
    )
    decision = plan.resolve(ctx)
    assert decision.family == ("chatgpt" if method == "initialize" else "claude")
    assert (decision.adapter, decision.source) == ("openai", "legacy")


@pytest.mark.asyncio
async def test_server_mappings_and_aliases_remain_independent_for_the_same_context() -> None:
    async def respond(context: Context) -> dict[str, object]:
        return {"capabilities": {}}

    ctx = _context(b"Claude", b"")
    configured = create_routed_events_compatibility((("claude", "openai"),), lambda ctx: True)
    empty = create_routed_events_compatibility((), lambda ctx: True)
    assert await DiscoveryAliases(configured, lambda ctx: True)(ctx, respond) == {"capabilities": {"events": {}}}
    assert await DiscoveryAliases(empty, lambda ctx: True)(ctx, respond) == {"capabilities": {}}
    assert await DiscoveryAliases(configured, lambda ctx: False)(ctx, respond) == {"capabilities": {}}


def test_static_injection_ignores_family() -> None:
    ctx = _context(b"ChatGPT", b"")
    native = ServerCompatibility().resolve(ctx)
    openai = create_openai_events_compatibility().resolve(ctx)
    assert (native.adapter, native.source) == ("native", "static")
    assert (openai.adapter, openai.source) == ("openai", "static")


@pytest.mark.asyncio
async def test_one_guarded_handler_selects_verification_error_per_request() -> None:
    async def failed_challenge(context: Context, params: RequestParams) -> None:
        raise MCPError(-32027, "Callback verification failed")

    mapping = (("chatgpt", "original"), ("claude", "openai"), ("openai_mcp", "native"))
    handler = create_routed_events_compatibility(mapping, lambda ctx: True).adapt(failed_challenge)
    params = SubscribeEventsParams.model_validate({
        "name": "changed", "delivery": {"mode": "webhook", "url": "https://example.org", "secret": "unused"},
    })
    for agent, code in ((b"ChatGPT", -32015), (b"openai-mcp", -32027), (b"Claude", -32015), (b"", -32027)):
        with pytest.raises(MCPError) as error:
            await handler(replace(_context(agent, b""), method="events/subscribe"), params)
        assert error.value.code == code
