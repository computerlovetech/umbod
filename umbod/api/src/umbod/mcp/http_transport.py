from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import TypedDict, Unpack

from umbod.core.signals import SignalPublisher
from umbod.http_metadata import HttpMetadataMiddleware
from umbod.infrastructure import DiscoveryAliases, ServerCompatibility
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST, current_request_connector_scope
from umbod.mcp.logging.disconnect import BodyDisconnect, ObserveBodyDisconnect
from umbod.mcp.logging.protocol import ObserveProtocol, ProtocolCompletion

from fastmcp import FastMCP
from fastmcp.server.auth.middleware import RequireAuthMiddleware
from fastmcp.server.http import StarletteWithLifespan, StreamableHTTPASGIApp
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.streamable_http_manager import RequestBodyLimitMiddleware, StreamableHTTPSessionManager
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_NAME_HEADER
from mcp_types import HEADER_MISMATCH
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.routing import Route

MAX_MCP_REQUEST_BODY_BYTES = 64 * 1024 * 1024


def public_request(context: ServerRequestContext[object, Request]) -> bool:
    return not current_request_connector_scope() and not (
        context.request is not None and context.request.scope.get(CONNECTOR_SCOPED_HTTP_REQUEST)
    )


def original_event_discovery(context: ServerRequestContext[object, Request]) -> bool:
    request = context.request
    return (
        request is not None
        and context.protocol_version == "2026-07-28"
        and request.scope.get("query_string") == b"event_discovery=original"
        and request.scope.get("path") == "/mcp"
        and request.scope.get("raw_path", b"/mcp") == b"/mcp"
        and isinstance(request.scope.get("user"), AuthenticatedUser)
        and public_request(context)
    )


def validate_event_headers(context: ServerRequestContext[object, Request]) -> None:
    if context.method == "events/list" and context.request is not None and MCP_NAME_HEADER in context.request.headers:
        raise MCPError(code=HEADER_MISMATCH, message="Unexpected Mcp-Name header")


async def _preserve_http_trace(ctx: ServerRequestContext[object, Request], call_next: CallNext) -> HandlerResult:
    params = ctx.params
    if ctx.request is not None and params:
        meta = params.get("_meta")
        if isinstance(meta, Mapping) and ("traceparent" in meta or "tracestate" in meta):
            filtered = {key: value for key, value in meta.items() if key not in {"traceparent", "tracestate"}}
            ctx = replace(ctx, params={**params, "_meta": filtered})
    return await call_next(ctx)


def configure_request_body_limit(app: Starlette, path: str, max_request_body_bytes: int) -> StreamableHTTPSessionManager:
    endpoints = [route.endpoint for route in app.routes if isinstance(route, Route) and route.path == path]
    if len(endpoints) != 1:
        raise RuntimeError("Unsupported MCP HTTP route composition")
    endpoint = endpoints[0]
    if isinstance(endpoint, RequireAuthMiddleware):
        endpoint = endpoint.app
    if not isinstance(endpoint, StreamableHTTPASGIApp):
        raise RuntimeError("Unsupported MCP HTTP endpoint")
    manager = endpoint.session_manager
    if not isinstance(manager, StreamableHTTPSessionManager):
        raise RuntimeError("MCP HTTP session manager unavailable")
    limiter = manager.asgi_app
    if not isinstance(limiter, RequestBodyLimitMiddleware):
        raise RuntimeError("Unsupported MCP HTTP request body limiter")
    limiter.max_body_size = max_request_body_bytes
    manager.max_request_body_size = max_request_body_bytes
    return manager


class _ObservationOptions(TypedDict, total=False):
    protocol_observations: SignalPublisher[ProtocolCompletion]


def create_observed_mcp_http_app(
    mcp: FastMCP, *, path: str, max_request_body_bytes: int, disconnects: SignalPublisher[BodyDisconnect],
    **options: Unpack[_ObservationOptions],
) -> StarletteWithLifespan:
    app = create_mcp_http_app(mcp, path=path, max_request_body_bytes=max_request_body_bytes, **options)
    for route in app.routes:
        if isinstance(route, Route) and route.path == path:
            route.app = ObserveBodyDisconnect(route.app, disconnects)
    return app


def create_mcp_http_app(
    mcp: FastMCP, *, path: str, max_request_body_bytes: int,
    **options: Unpack[_ObservationOptions],
) -> StarletteWithLifespan:
    if max_request_body_bytes <= 0:
        raise ValueError("MCP HTTP request body limit must be positive")
    app = mcp.http_app(path=path)
    original_lifespan = app.router.lifespan_context
    compatibility: ServerCompatibility = getattr(mcp, "server_compatibility", ServerCompatibility())
    discovery = DiscoveryAliases(compatibility.capabilities, public_request, compatibility.original_discovery)
    observations = options.get("protocol_observations")
    observer = (
        ObserveProtocol(observations, public_request, compatibility.original_discovery)
        if observations is not None else None
    )

    async def observe_app(ctx: ServerRequestContext[object, Request], call_next: CallNext) -> HandlerResult:
        if observer is None or ctx.request is None or ctx.request.scope.get("app") is not app:
            return await call_next(ctx)
        return await observer(ctx, call_next)

    @asynccontextmanager
    async def lifespan(application: Starlette) -> AsyncIterator[None]:
        async with original_lifespan(application):
            manager = configure_request_body_limit(app, path, max_request_body_bytes)
            if discovery.keys and discovery not in manager.app.middleware:
                manager.app.middleware.insert(0, discovery)
            if _preserve_http_trace not in manager.app.middleware:
                manager.app.middleware.insert(0, _preserve_http_trace)
            if observer is None or observe_app in manager.app.middleware:
                yield
                return
            manager.app.middleware.insert(0, observe_app)
            try:
                yield
            finally:
                manager.app.middleware.remove(observe_app)

    app.router.lifespan_context = lifespan
    app.middleware_stack = HttpMetadataMiddleware(app.build_middleware_stack())
    return app
