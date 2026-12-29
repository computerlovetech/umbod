from dataclasses import replace
from typing import cast

import pytest
from fastmcp.server.extensions import MethodBinding
from fastmcp_events.models import SubscribeEventsParams, SubscribeEventsResult
from mcp.server.context import ServerRequestContext
from mcp.server.session import ServerSession
from mcp.shared.exceptions import MCPError
from mcp_types import RequestParams
from starlette.requests import Request

from umbod.infrastructure.mcp.server.compatibility import (
    Contribution, DiscoveryAliases, ServerCompatibility, create_openai_events_compatibility,
    create_routed_events_compatibility,
)
from umbod.infrastructure.mcp.server.compatibility.openai import OPENAI_EVENTS


type Context = ServerRequestContext[object, Request]


def _context(method: str) -> Context:
    return ServerRequestContext(
        session=cast(ServerSession, object()), lifespan_context={}, protocol_version="2026-07-28", method=method,
    )


async def _guard(context: Context, params: RequestParams) -> None:
    raise MCPError(-32024, "Forbidden")


def _binding(method: str) -> MethodBinding:
    return MethodBinding(method, RequestParams, _guard, frozenset({"2026-07-28"}))


@pytest.mark.parametrize(("extra", "reason"), [
    (Contribution(frozenset({"events"}), frozenset(), ()), "Duplicate compatibility capability"),
    (Contribution(frozenset(), frozenset({("events/list", "2025-03-26")}), ()), "Duplicate compatibility method version"),
])
def test_duplicate_additions_fail_before_registration(extra: Contribution, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        ServerCompatibility((OPENAI_EVENTS, extra))


def test_missing_required_binding_rejects_the_whole_contribution() -> None:
    original = _binding("events/list")
    with pytest.raises(ValueError, match="Missing required compatibility binding"):
        ServerCompatibility((OPENAI_EVENTS,)).bindings((original,))
    assert original.protocol_versions == {"2026-07-28"}


def test_addition_cannot_claim_a_native_version() -> None:
    conflicting = Contribution(frozenset(), frozenset({("events/list", "2026-07-28")}), ())
    with pytest.raises(ValueError, match="Compatibility method version already supported"):
        ServerCompatibility((conflicting,)).bindings((_binding("events/list"),))


def test_legacy_additions_preserve_guards_and_leave_native_bindings_untouched() -> None:
    native = tuple(_binding(f"events/{name}") for name in ("list", "subscribe", "unsubscribe", "poll"))
    expanded = ServerCompatibility((OPENAI_EVENTS,)).bindings(native)
    assert expanded[-1] is native[-1]
    for original, binding in zip(native[:-1], expanded[:-1], strict=True):
        assert binding.handler is original.handler
        assert binding.params_type is original.params_type
        assert binding.protocol_versions >= {"2025-03-26", "2025-11-25", "2026-07-28"}
    assert ServerCompatibility().bindings(native) == native
    assert all(item.protocol_versions == {"2026-07-28"} for item in native)


@pytest.mark.asyncio
async def test_discovery_copies_capabilities_without_overwriting_native_keys() -> None:
    original = {"capabilities": {"tools": {"listChanged": True}}, "resultType": "complete"}

    async def respond(context: Context) -> dict[str, object]:
        return original

    plan = create_openai_events_compatibility()
    extra = Contribution(frozenset({"tools"}), frozenset(), ())
    aliases = DiscoveryAliases(replace(plan, contributions=(*plan.contributions, extra)), lambda ctx: True)
    assert await aliases(_context("server/discover"), respond) == {
        "capabilities": {"events": {}, "tools": {"listChanged": True}}, "resultType": "complete",
    }
    assert original["capabilities"] == {"tools": {"listChanged": True}}
    assert await aliases(_context("tools/list"), respond) is original


@pytest.mark.asyncio
async def test_original_discovery_skips_only_the_contributed_events_alias() -> None:
    plan = create_routed_events_compatibility((("chatgpt", "original"),), lambda ctx: True)
    extra = Contribution(frozenset({"other"}), frozenset(), ())
    aliases = DiscoveryAliases(replace(plan, contributions=(*plan.contributions, extra)), lambda ctx: True)
    request = Request({"type": "http", "headers": [(b"user-agent", b"ChatGPT")]})
    ctx = replace(_context("server/discover"), request=request)
    native = {"tools": {"listChanged": True}}

    async def respond(context: Context) -> dict[str, object]:
        return {"capabilities": native}

    assert await aliases(ctx, respond) == {"capabilities": {"other": {}, **native}}
    native["events"] = {"native": True}
    assert await aliases(ctx, respond) == {"capabilities": {"other": {}, **native}}
    assert aliases.keys == {"events", "other"}


@pytest.mark.asyncio
async def test_nullable_subscription_cursor_remains_explicit_on_the_wire() -> None:
    async def subscribe(context: Context, params: SubscribeEventsParams) -> SubscribeEventsResult:
        return SubscribeEventsResult(id="sub", refresh_before="2030-01-01T00:00:00Z", cursor=None)

    params = SubscribeEventsParams.model_validate({
        "name": "changed", "delivery": {"mode": "webhook", "url": "https://example.org", "secret": "unused"},
    })
    handler = ServerCompatibility((OPENAI_EVENTS,)).adapt(subscribe)
    assert await handler(_context("events/subscribe"), params) == {
        "id": "sub", "refreshBefore": "2030-01-01T00:00:00Z", "cursor": None,
        "truncated": False, "resultType": "complete",
    }
