from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from umbod.core.signals import SignalPublisher
from umbod.http_metadata import HttpMetadataMiddleware
from umbod.mcp.logging.disconnect import BodyDisconnect, ObserveBodyDisconnect

from fastmcp import FastMCP
from fastmcp.server.auth.middleware import RequireAuthMiddleware
from fastmcp.server.http import StarletteWithLifespan, StreamableHTTPASGIApp
from mcp.server.context import ServerRequestContext
from mcp.server.streamable_http_manager import RequestBodyLimitMiddleware, StreamableHTTPSessionManager
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_NAME_HEADER, decode_header_value
from mcp_types import HEADER_MISMATCH
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.routing import Route

MAX_MCP_REQUEST_BODY_BYTES = 64 * 1024 * 1024


def validate_event_headers(context: ServerRequestContext[object, Request]) -> None:
    if context.request is None:
        return
    header = context.request.headers.get(MCP_NAME_HEADER)
    if context.method == "events/list":
        if header is not None:
            raise MCPError(code=HEADER_MISMATCH, message="Unexpected Mcp-Name header")
        return
    name = (context.params or {}).get("name")
    if header is None or decode_header_value(header) != name:
        raise MCPError(code=HEADER_MISMATCH, message="Mcp-Name does not match the event name")


def configure_request_body_limit(app: Starlette, path: str, max_request_body_bytes: int) -> None:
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


def create_observed_mcp_http_app(
    mcp: FastMCP, *, path: str, max_request_body_bytes: int, disconnects: SignalPublisher[BodyDisconnect],
) -> StarletteWithLifespan:
    app = create_mcp_http_app(mcp, path=path, max_request_body_bytes=max_request_body_bytes)
    for route in app.routes:
        if isinstance(route, Route) and route.path == path:
            route.app = ObserveBodyDisconnect(route.app, disconnects)
    return app


def create_mcp_http_app(
    mcp: FastMCP, *, path: str, max_request_body_bytes: int,
) -> StarletteWithLifespan:
    if max_request_body_bytes <= 0:
        raise ValueError("MCP HTTP request body limit must be positive")
    app = mcp.http_app(path=path)
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Starlette) -> AsyncIterator[None]:
        async with original_lifespan(application):
            configure_request_body_limit(app, path, max_request_body_bytes)
            yield

    app.router.lifespan_context = lifespan
    app.middleware_stack = HttpMetadataMiddleware(app.build_middleware_stack())
    return app
