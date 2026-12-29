from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from mcp.server.context import ServerRequestContext
from mcp_types import CLIENT_INFO_META_KEY
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS
from starlette.requests import Request

from umbod.proxies import read_model_field

EventsClientFamily = Literal["chatgpt", "openai_mcp", "claude"]
EventsAdapter = Literal["original", "openai", "native"]
EventsAdapterMapping = tuple[tuple[EventsClientFamily, EventsAdapter], ...]

type Context = ServerRequestContext[object, Request]
type Eligibility = Callable[[Context], bool]
type ClientFamily = EventsClientFamily | Literal["unknown"]


@dataclass(frozen=True, slots=True)
class EventsDecision:
    family: ClientFamily
    adapter: EventsAdapter
    source: Literal["family", "default", "legacy", "static"]

    @property
    def uses_original_catalogue(self) -> bool:
        return self.adapter == "original"

    @property
    def allows_events_alias(self) -> bool:
        return self.source == "static" or self.adapter == "openai"

    @property
    def uses_adapted_handler(self) -> bool:
        return self.adapter in {"original", "openai"}


def _client_family(ctx: Context) -> ClientFamily:
    agent = ctx.request.headers.get("user-agent", "") if ctx.request is not None else ""
    products = {token.partition("/")[0].lower() for token in agent.split()}
    if ctx.method == "initialize":
        info = read_model_field(ctx.params, "clientInfo")
    else:
        info = read_model_field(read_model_field(ctx.params, "_meta"), CLIENT_INFO_META_KEY)
    name = read_model_field(info, "name")
    if isinstance(name, str):
        products.add(name.lower())
    if "chatgpt" in products:
        return "chatgpt"
    if "openai-mcp" in products:
        return "openai_mcp"
    if products.intersection({"claude", "claude-code", "claude-desktop"}):
        return "claude"
    return "unknown"


@dataclass(frozen=True, slots=True)
class StaticEvents:
    adapter: Literal["native", "openai"]

    def __call__(self, ctx: Context) -> EventsDecision:
        return EventsDecision(_client_family(ctx), self.adapter, "static")


@dataclass(frozen=True, slots=True)
class RoutedEvents:
    mapping: EventsAdapterMapping
    eligible: Eligibility

    def __call__(self, ctx: Context) -> EventsDecision:
        family = _client_family(ctx)
        if ctx.method == "initialize" or ctx.protocol_version in HANDSHAKE_PROTOCOL_VERSIONS:
            return EventsDecision(family, "openai", "legacy")
        if ctx.protocol_version != "2026-07-28" or ctx.request is None or not self.eligible(ctx):
            return EventsDecision(family, "native", "default")
        for configured, adapter in self.mapping:
            if configured == family:
                return EventsDecision(family, adapter, "family")
        return EventsDecision(family, "native", "default")
