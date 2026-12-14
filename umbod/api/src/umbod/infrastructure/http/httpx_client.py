import ssl
from collections.abc import AsyncIterator, Awaitable, Mapping, MutableMapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Protocol, Self, overload

import httpx
import httpx2
from pydantic import JsonValue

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
    httpx.HTTPError, httpx.InvalidURL, httpx.StreamError,
    httpx2.HTTPError, httpx2.InvalidURL, httpx2.StreamError,
)


class _NativeUrl(Protocol):
    @property
    def is_absolute_url(self) -> bool: ...

    def join(self, url: str, /) -> Self: ...

    def copy_merge_params(self, params: Mapping[str, str | int], /) -> Self: ...


class _RequestConstructor[UrlT, RequestT](Protocol):
    @overload
    def __call__(
        self,
        method: str,
        url: UrlT,
        *,
        headers: Mapping[str, str],
        extensions: Mapping[str, object],
        json: JsonValue,
    ) -> RequestT: ...

    @overload
    def __call__(
        self,
        method: str,
        url: UrlT,
        *,
        headers: Mapping[str, str],
        extensions: Mapping[str, object],
        content: bytes,
    ) -> RequestT: ...


class _NativeResponse[RequestT](Protocol):
    @property
    def next_request(self) -> RequestT | None: ...

    @property
    def status_code(self) -> int: ...

    @property
    def headers(self) -> Mapping[str, str]: ...

    def aiter_bytes(self) -> AsyncIterator[bytes]: ...

    async def aclose(self) -> None: ...


class _NativeSender[RequestT](Protocol):
    def __call__(
        self,
        request: RequestT,
        /,
        *,
        auth: None,
        follow_redirects: bool,
        stream: bool,
    ) -> Awaitable[_NativeResponse[RequestT]]: ...


@dataclass(frozen=True)
class _StreamingResponse:
    status_code: int
    headers: Mapping[str, str] = field(repr=False)
    chunks: AsyncIterator[bytes] = field(repr=False)

    def aiter_bytes(self) -> AsyncIterator[bytes]:
        return self.chunks


class _CleanupProtectedStream(httpx.AsyncByteStream, httpx2.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream | httpx2.AsyncByteStream) -> None:
        self._stream = stream

    @property
    def elapsed(self) -> timedelta | None:
        return getattr(self._stream, "elapsed", None)

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._stream.__aiter__()

    async def aclose(self) -> None:
        await _close(self._stream.aclose())


class HttpxClientProxy:
    def __init__(self, client: httpx.AsyncClient | httpx2.AsyncClient) -> None:
        self._client = client

    @property
    def base_url(self) -> str:
        return str(self._client.base_url)

    @asynccontextmanager
    async def stream(self, request: HttpRequest) -> AsyncIterator[AsyncHttpStreamResponse]:
        try:
            response = await self._send(request)
            try:
                if isinstance(response, (httpx.Response, httpx2.Response)) and isinstance(
                    response.stream, (httpx.AsyncByteStream, httpx2.AsyncByteStream),
                ):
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

    async def _send(self, request: HttpRequest) -> _NativeResponse[httpx.Request | httpx2.Request]:
        client = self._client
        follow_redirects = (
            request.redirects is HttpRedirectPolicy.CLIENT_DEFAULT and client.follow_redirects
        )
        default_headers = _default_headers(client.headers)
        if isinstance(client, httpx2.AsyncClient):
            outgoing = _build_request(
                request, httpx2.URL(request.url), client.base_url,
                httpx2.Headers(default_headers), httpx2.Timeout, httpx2.Request,
            )
            return await _send_with_redirects(outgoing, client.send, follow_redirects, client.max_redirects)
        outgoing = _build_request(
            request, httpx.URL(request.url), client.base_url,
            httpx.Headers(default_headers), httpx.Timeout, httpx.Request,
        )
        return await _send_with_redirects(outgoing, client.send, follow_redirects, client.max_redirects)

    async def aclose(self) -> None:
        await _close(self._client.aclose())


def _default_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        name: headers[name]
        for name in ("accept", "accept-encoding", "connection", "user-agent")
        if name in headers
    }


def _build_request[UrlT: _NativeUrl, RequestT](
    request: HttpRequest,
    url: UrlT,
    base_url: UrlT,
    headers: MutableMapping[str, str],
    timeout: type[httpx.Timeout] | type[httpx2.Timeout],
    constructor: _RequestConstructor[UrlT, RequestT],
) -> RequestT:
    if not url.is_absolute_url:
        url = base_url.join(request.url)
    if request.query:
        url = url.copy_merge_params(request.query)
    headers.update(request.headers)
    extensions: dict[str, object] = {}
    if request.timeout is not ClientHttpTimeout.DEFAULT:
        extensions["timeout"] = timeout(request.timeout).as_dict()
    if isinstance(request.body, JsonHttpBody):
        if request.body.value is None:
            headers.setdefault("content-type", "application/json")
            return constructor(request.method, url, headers=headers, extensions=extensions, content=b"null")
        return constructor(request.method, url, headers=headers, extensions=extensions, json=request.body.value)
    return constructor(request.method, url, headers=headers, extensions=extensions, json=None)


async def _send_with_redirects[RequestT: (httpx.Request, httpx2.Request)](
    outgoing: RequestT,
    send: _NativeSender[RequestT],
    follow_redirects: bool,
    max_redirects: int,
) -> _NativeResponse[RequestT]:
    redirects = 0
    while True:
        with outbound_trace(outgoing) as span:
            response = await send(outgoing, auth=None, follow_redirects=False, stream=True)
            record_http_status(span, response.status_code, server=False)
        next_request = response.next_request
        if not follow_redirects or next_request is None:
            return response
        if _origin(next_request.url) != _origin(outgoing.url):
            return response
        await _close(response.aclose())
        redirects += 1
        if redirects > max_redirects:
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


async def _read_chunks(
    response: _NativeResponse[httpx.Request | httpx2.Request],
) -> AsyncIterator[bytes]:
    try:
        async for chunk in response.aiter_bytes():
            yield chunk
    except _HTTP_LIBRARY_ERRORS as error:
        raise _transport_error(error) from error


def _origin(url: httpx.URL | httpx2.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


def _transport_error(error: BaseException) -> HttpTransportError:
    if isinstance(error, (httpx.TimeoutException, httpx2.TimeoutException)):
        return HttpTimeoutError("HTTP request timed out")
    if isinstance(error, (httpx.ConnectError, httpx2.ConnectError)) and _has_tls_cause(error):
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
