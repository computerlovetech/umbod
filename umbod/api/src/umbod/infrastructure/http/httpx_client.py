import ssl
from collections.abc import AsyncIterator, Awaitable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta

import httpx2

from umbod.core.network.http import (
    AsyncHttpStreamResponse,
    ClientHttpTimeout,
    HttpRedirectPolicy,
    HttpRequest,
    HttpTimeoutError,
    HttpTlsError,
    HttpTransportError,
    JsonHttpBody,
)
from umbod.async_lifecycle import complete_cleanup
from umbod.tracing import record_http_status

from .propagation import outbound_trace


_HTTP_LIBRARY_ERRORS = (
    httpx2.HTTPError, httpx2.InvalidURL, httpx2.StreamError,
)


@dataclass(frozen=True)
class _StreamingResponse:
    status_code: int
    headers: Mapping[str, str] = field(repr=False)
    chunks: AsyncIterator[bytes] = field(repr=False)

    def aiter_bytes(self) -> AsyncIterator[bytes]:
        return self.chunks


class _CleanupProtectedStream(httpx2.AsyncByteStream):
    def __init__(self, stream: httpx2.AsyncByteStream) -> None:
        self._stream = stream

    @property
    def elapsed(self) -> timedelta | None:
        return getattr(self._stream, "elapsed", None)

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._stream.__aiter__()

    async def aclose(self) -> None:
        await _close(self._stream.aclose())


class HttpxClientProxy:
    def __init__(self, client: httpx2.AsyncClient) -> None:
        self._client = client

    @property
    def base_url(self) -> str:
        return str(self._client.base_url)

    @asynccontextmanager
    async def stream(self, request: HttpRequest) -> AsyncIterator[AsyncHttpStreamResponse]:
        try:
            response = await self._send(request)
            try:
                if isinstance(response.stream, httpx2.AsyncByteStream):
                    response.stream = _CleanupProtectedStream(response.stream)
                yield _StreamingResponse(
                    status_code=response.status_code,
                    headers=dict(response.headers.items()),
                    chunks=_read_chunks(response),
                )
            finally:
                await _close(response.aclose())
        except _HTTP_LIBRARY_ERRORS as error:
            raise _transport_error(error) from error

    async def _send(self, request: HttpRequest) -> httpx2.Response:
        client = self._client
        follow_redirects = (
            request.redirects is HttpRedirectPolicy.CLIENT_DEFAULT and client.follow_redirects
        )
        outgoing = _build_request(request, client)
        return await _send_with_redirects(outgoing, client, follow_redirects)

    async def aclose(self) -> None:
        await _close(self._client.aclose())


def _default_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        name: headers[name]
        for name in ("accept", "accept-encoding", "connection", "user-agent")
        if name in headers
    }


def _build_request(request: HttpRequest, client: httpx2.AsyncClient) -> httpx2.Request:
    headers = httpx2.Headers(_default_headers(client.headers))
    url = httpx2.URL(request.url)
    if not url.is_absolute_url:
        url = client.base_url.join(request.url)
    if request.query:
        url = url.copy_merge_params(request.query)
    headers.update(request.headers)
    extensions: dict[str, object] = {}
    if request.timeout is not ClientHttpTimeout.DEFAULT:
        extensions["timeout"] = httpx2.Timeout(request.timeout).as_dict()
    if isinstance(request.body, JsonHttpBody):
        if request.body.value is None:
            headers.setdefault("content-type", "application/json")
            return httpx2.Request(request.method, url, headers=headers, extensions=extensions, content=b"null")
        return httpx2.Request(request.method, url, headers=headers, extensions=extensions, json=request.body.value)
    return httpx2.Request(request.method, url, headers=headers, extensions=extensions, json=None)


async def _send_with_redirects(
    outgoing: httpx2.Request, client: httpx2.AsyncClient, follow_redirects: bool,
) -> httpx2.Response:
    redirects = 0
    while True:
        with outbound_trace(outgoing) as span:
            response = await client.send(outgoing, auth=None, follow_redirects=False, stream=True)
            record_http_status(span, response.status_code, server=False)
        next_request = response.next_request
        if not follow_redirects or next_request is None:
            return response
        if _origin(next_request.url) != _origin(outgoing.url):
            return response
        await _close(response.aclose())
        redirects += 1
        if redirects > client.max_redirects:
            raise HttpTransportError("HTTP redirect limit exceeded")
        if "cookie" in outgoing.headers:
            next_request.headers["cookie"] = outgoing.headers["cookie"]
        else:
            next_request.headers.pop("cookie", None)
        if "traceparent" not in outgoing.headers:
            next_request.headers.pop("traceparent", None)
        outgoing = next_request


async def _close(operation: Awaitable[None]) -> None:
    failure: HttpTransportError | None = None

    async def capture_failure() -> None:
        nonlocal failure
        try:
            await operation
        except HttpTransportError as error:
            failure = error
        except _HTTP_LIBRARY_ERRORS as error:
            failure = _transport_error(error)
            failure.__cause__ = error

    await complete_cleanup(capture_failure())
    if failure is not None:
        raise failure


async def _read_chunks(response: httpx2.Response) -> AsyncIterator[bytes]:
    try:
        async for chunk in response.aiter_bytes():
            yield chunk
    except _HTTP_LIBRARY_ERRORS as error:
        raise _transport_error(error) from error


def _origin(url: httpx2.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


def _transport_error(error: BaseException) -> HttpTransportError:
    if isinstance(error, httpx2.TimeoutException):
        return HttpTimeoutError("HTTP request timed out")
    if isinstance(error, httpx2.ConnectError) and _has_tls_cause(error):
        return HttpTlsError("HTTP TLS connection failed")
    return HttpTransportError("HTTP request failed")


def _has_tls_cause(error: BaseException) -> bool:
    current: BaseException | None = error
    visited: set[int] = set()
    while current is not None and id(current) not in visited:
        if isinstance(current, (ssl.SSLError, ssl.CertificateError)):
            return True
        visited.add(id(current))
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    return False
