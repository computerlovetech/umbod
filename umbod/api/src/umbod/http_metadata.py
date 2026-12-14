from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional
from uuid import uuid4

from opentelemetry.trace import Span
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from umbod.build_identity import UMBOD_RELEASE, UMBOD_REVISION
from umbod.tracing import http_server_span, record_http_status


@dataclass(slots=True)
class _HttpRequestLifetime:
    request_id: str
    server_span: Span
    active: bool


_request_id: ContextVar[Optional[str]] = ContextVar("umbod_request_id", default=None)
_http_request: ContextVar[_HttpRequestLifetime | None] = ContextVar("umbod_http_request", default=None)


def current_request_id() -> Optional[str]:
    return _request_id.get()


def current_http_request_id() -> str | None:
    request = _http_request.get()
    return request.request_id if request is not None and request.active else None


@contextmanager
def _http_request_context(request_id: str, server_span: Span) -> Iterator[None]:
    request = _HttpRequestLifetime(request_id, server_span, active=True)
    token = _http_request.set(request)
    try:
        yield
    finally:
        request.active = False
        _http_request.reset(token)


@contextmanager
def request_id_context(request_id: str) -> Iterator[None]:
    token = _request_id.set(request_id)
    try:
        yield
    finally:
        _request_id.reset(token)


@contextmanager
def http_request_context(scope: Scope) -> Iterator[str]:
    existing = scope.get("umbod.request_id")
    if existing is not None and existing == current_http_request_id():
        yield existing
        return
    request_id = uuid4().hex
    scope["umbod.request_id"] = request_id
    try:
        with (
            request_id_context(request_id),
            http_server_span(scope.get("headers", ())) as span,
            _http_request_context(request_id, span),
        ):
            yield request_id
    finally:
        if existing is None:
            scope.pop("umbod.request_id", None)
        else:
            scope["umbod.request_id"] = existing


class HttpMetadataMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_metadata(message: Message) -> None:
            if message["type"] == "http.response.start":
                request = _http_request.get()
                if request is not None and request.active:
                    record_http_status(request.server_span, message.get("status"), server=True)
                headers = MutableHeaders(scope=message)
                headers["X-Umbod-Version"] = UMBOD_RELEASE
                headers["X-Umbod-Revision"] = UMBOD_REVISION
                headers["X-Request-ID"] = request_id
            await send(message)

        with http_request_context(scope) as request_id:
            await self.app(scope, receive, send_with_metadata)


class HttpMetadataStarlette(Starlette):
    def build_middleware_stack(self) -> ASGIApp:
        return HttpMetadataMiddleware(super().build_middleware_stack())
