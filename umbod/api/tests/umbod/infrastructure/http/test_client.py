import asyncio
import gzip
import logging
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import replace
from inspect import BoundArguments, signature

import httpx2
import pytest
from pydantic import ValidationError

from umbod.core.network.http import (
    AsyncHttpClient,
    ClientHttpTimeout,
    HttpRedirectPolicy,
    HttpRequest,
    HttpTimeoutError,
    HttpTlsError,
    HttpTransportError,
    JsonHttpBody,
    NoHttpBody,
)
from umbod.infrastructure.http import (
    AsyncJsonHttpClient,
    HttpRequestError,
    JsonHttpLimits,
    OutboundHttpClientFactory,
    OutboundHttpClientOptions,
)
from umbod.infrastructure.http.httpx_client import HttpxClientProxy
from umbod.mcp.messaging.transport import HttpProjectionEventReader
from umbod.tracing import current_trace, operation_span, trace_headers


class _ControlledStream(httpx2.AsyncByteStream):
    def __init__(self) -> None:
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"first"
        yield b"second"

    async def aclose(self) -> None:
        self.closed = True


@asynccontextmanager
async def _created_client(
    create: Callable[[], AsyncHttpClient],
) -> AsyncIterator[tuple[HttpxClientProxy, httpx2.AsyncClient, BoundArguments]]:
    constructor = httpx2.AsyncClient
    created: list[tuple[httpx2.AsyncClient, BoundArguments]] = []

    def record_client(**kwargs: object) -> httpx2.AsyncClient:
        options = signature(constructor).bind(**kwargs)
        raw = constructor(**options.kwargs)
        options.apply_defaults()
        created.append((raw, options))
        return raw

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(httpx2, "AsyncClient", record_client)
        client = create()
    async with aclosing(client):
        assert isinstance(client, HttpxClientProxy)
        (raw, options), = created
        yield client, raw, options
    assert raw.is_closed


@pytest.mark.asyncio
async def test_hardened_factory_disables_environment_and_redirects() -> None:
    factory = OutboundHttpClientFactory.hardened(1.0, 2.0, 3.0, 4.0)

    async with _created_client(factory.create) as (_, raw, _):
        assert raw.trust_env is False
        assert raw.follow_redirects is False


@pytest.mark.asyncio
@pytest.mark.parametrize("hardened", [True, False], ids=["hardened", "explicit"])
async def test_factory_applies_native_configuration(
    hardened: bool,
) -> None:
    if hardened:
        factory = OutboundHttpClientFactory.hardened(1.0, 2.0, 3.0, 4.0)
        expected_pool = (100, 20, 5.0)
    else:
        options = OutboundHttpClientOptions(
            use_environment_settings=True,
            follow_redirects=True,
            max_connections=8,
            max_idle_connections=2,
            idle_connection_timeout_seconds=30.0,
        )
        factory = OutboundHttpClientFactory(1.0, 2.0, 3.0, 4.0, options=options)
        expected_pool = (8, 2, 30.0)

    async with _created_client(lambda: factory.create_for_origin("https://api.example.test/")) as (client, raw, native):
        assert client.base_url == "https://api.example.test/"
        assert raw.trust_env is not hardened
        assert raw.follow_redirects is not hardened
        assert type(raw.timeout) is httpx2.Timeout
        assert raw.timeout.as_dict() == {"connect": 1.0, "read": 2.0, "write": 3.0, "pool": 4.0}
        limits = native.arguments["limits"]
        assert (limits.max_connections, limits.max_keepalive_connections, limits.keepalive_expiry) == expected_pool
        assert native.arguments["transport"] is None
        context = httpx2.create_ssl_context(verify=native.arguments["verify"], trust_env=raw.trust_env)
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname


def test_client_options_reject_idle_pool_larger_than_total_pool() -> None:
    with pytest.raises(ValidationError, match="Maximum idle connections"):
        OutboundHttpClientOptions(
            use_environment_settings=False,
            follow_redirects=False,
            max_connections=2,
            max_idle_connections=3,
            idle_connection_timeout_seconds=5.0,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("origin_bound", [False, True], ids=["absolute", "relative"])
async def test_proxy_streams_requests_and_responses_through_the_neutral_port(origin_bound: bool) -> None:
    stream = _ControlledStream()
    timeout = ClientHttpTimeout.DEFAULT if origin_bound else 2.5
    expected_timeout = (
        {"connect": 1.0, "read": 2.0, "write": 3.0, "pool": 4.0}
        if origin_bound else dict.fromkeys(("connect", "read", "write", "pool"), 2.5)
    )

    async def respond(request: httpx2.Request) -> httpx2.Response:
        assert isinstance(request, httpx2.Request)
        assert request.method == "POST"
        assert str(request.url) == "https://api.example.test/root/items?limit=2&sort=name&page=1"
        assert request.headers["Authorization"] == "Bearer explicit-token"
        assert request.headers["Accept"] == "application/json"
        assert request.headers["Content-Type"] == "application/json"
        assert request.content == b'{"name":"item"}'
        assert request.extensions["timeout"] == expected_timeout
        return httpx2.Response(401, headers=[
            ("WWW-Authenticate", 'Bearer resource_metadata="https://api.example.test/metadata"'),
            ("WWW-Authenticate", 'Basic realm="private"'),
        ], stream=stream)

    client = HttpxClientProxy(httpx2.AsyncClient(
        base_url="https://api.example.test/root" if origin_bound else "",
        transport=httpx2.MockTransport(respond),
        timeout=httpx2.Timeout(connect=1.0, read=2.0, write=3.0, pool=4.0),
    ))
    path = "items?limit=1&sort=name"
    request = replace(
        _get_request(),
        method="POST",
        url=path if origin_bound else f"https://api.example.test/root/{path}",
        headers={"Authorization": "Bearer explicit-token", "Accept": "application/json"},
        query={"limit": 2, "page": 1},
        body=JsonHttpBody({"name": "item"}),
        timeout=timeout,
    )
    async with aclosing(client), client.stream(request) as response:
        assert not isinstance(response, httpx2.Response)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == (
            'Bearer resource_metadata="https://api.example.test/metadata", Basic realm="private"'
        )
        chunks = response.aiter_bytes()
        assert not stream.closed
        assert await anext(chunks) == b"first"
        assert not stream.closed
        assert await anext(chunks) == b"second"
    assert stream.closed


@pytest.mark.asyncio
async def test_proxy_distinguishes_explicit_json_null_from_no_body() -> None:
    payloads: list[tuple[bytes, str]] = []

    async def respond(request: httpx2.Request) -> httpx2.Response:
        payloads.append((request.content, request.headers.get("content-type", "")))
        return httpx2.Response(204)

    async with aclosing(HttpxClientProxy(httpx2.AsyncClient(transport=httpx2.MockTransport(respond)))) as client:
        request = replace(_get_request(), method="POST")
        for body in (NoHttpBody(), JsonHttpBody(None)):
            async with client.stream(replace(request, body=body)) as response:
                assert response.status_code == 204

    assert payloads == [(b"", ""), (b"null", "application/json")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_error,expected_error",
    [
        ("ConnectTimeout", HttpTimeoutError),
        ("ConnectError", HttpTransportError),
        ("ProtocolError", HttpTransportError),
    ],
)
async def test_proxy_maps_request_errors_to_neutral_exceptions(
    source_error: str, expected_error: type[HttpTransportError],
) -> None:
    async def fail(request: httpx2.Request) -> httpx2.Response:
        raise getattr(httpx2, source_error)("private transport failure")

    async with aclosing(HttpxClientProxy(httpx2.AsyncClient(transport=httpx2.MockTransport(fail)))) as client:
        with pytest.raises(expected_error) as caught:
            async with client.stream(_get_request()):
                pytest.fail("failed response was yielded")
    assert type(caught.value) is expected_error
    assert "private" not in str(caught.value)


@pytest.mark.asyncio
async def test_proxy_distinguishes_tls_from_other_connection_errors() -> None:
    async def fail(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("private connection failure") from ssl.SSLError("private TLS failure")

    async with aclosing(HttpxClientProxy(httpx2.AsyncClient(transport=httpx2.MockTransport(fail)))) as client:
        with pytest.raises(HttpTlsError, match="HTTP TLS connection failed"):
            async with client.stream(_get_request()):
                pytest.fail("failed response was yielded")


@pytest.mark.asyncio
async def test_proxy_translates_stream_read_timeout_and_closes_response() -> None:
    class TimedOutStream(_ControlledStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"first"
            raise httpx2.ReadTimeout("private timeout")

    stream = TimedOutStream()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=stream)

    async def read_stream(client: HttpxClientProxy) -> None:
        async with client.stream(_get_request()) as response:
            chunks = response.aiter_bytes()
            assert await anext(chunks) == b"first"
            await anext(chunks)

    async with aclosing(HttpxClientProxy(httpx2.AsyncClient(transport=httpx2.MockTransport(respond)))) as client:
        with pytest.raises(HttpTimeoutError, match=r"^HTTP request timed out$"):
            await read_stream(client)
        assert stream.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_credentials", [False, True], ids=["no-credentials", "explicit-credentials"])
async def test_proxy_only_follows_same_origin_without_ambient_credentials(
    explicit_credentials: bool,
) -> None:
    hits: list[str] = []
    intermediate = _ControlledStream()
    supplied_headers = (
        {"Authorization": "Bearer explicit-token", "Cookie": "session=explicit", "X-Api-Key": "explicit-secret"}
        if explicit_credentials else {}
    )

    async def respond(request: httpx2.Request) -> httpx2.Response:
        hits.append(str(request.url))
        assert {
            name: request.headers[name]
            for name in ("Authorization", "Cookie", "X-Api-Key")
            if name in request.headers
        } == supplied_headers
        assert request.headers["User-Agent"] == "parity-client"
        if request.url.path == "/items":
            return httpx2.Response(
                302, headers={"Location": "/next", "Set-Cookie": "session=intermediate"}, stream=intermediate,
            )
        assert intermediate.closed
        return httpx2.Response(302, headers={"Location": "https://other.example.test/"})

    raw_client = httpx2.AsyncClient(
        auth=("user", "secret"),
        cookies={"session": "ambient"},
        headers={"X-Api-Key": "ambient-secret", "User-Agent": "parity-client"},
        follow_redirects=True,
        transport=httpx2.MockTransport(respond),
    )
    async with aclosing(HttpxClientProxy(raw_client)) as client:
        request = replace(_get_request(), headers=supplied_headers, redirects=HttpRedirectPolicy.CLIENT_DEFAULT)
        async with client.stream(request) as response:
            assert response.status_code == 302
            assert response.headers["location"] == "https://other.example.test/"

    assert hits == ["https://api.example.test/items", "https://api.example.test/next"]


@pytest.mark.asyncio
async def test_proxy_declines_same_origin_redirect_when_denied() -> None:
    hits: list[str] = []

    async def respond(request: httpx2.Request) -> httpx2.Response:
        hits.append(request.url.path)
        if request.url.path == "/items":
            return httpx2.Response(302, headers={"Location": "/next"})
        return httpx2.Response(200)

    raw_client = httpx2.AsyncClient(follow_redirects=True, transport=httpx2.MockTransport(respond))
    async with aclosing(HttpxClientProxy(raw_client)) as client:
        async with client.stream(_get_request()) as response:
            assert response.status_code == 302
            assert response.headers["location"] == "/next"

    assert hits == ["/items"]


@pytest.mark.asyncio
async def test_proxy_closes_every_redirect_response_when_limit_is_exhausted() -> None:
    streams: list[_ControlledStream] = []

    async def respond(request: httpx2.Request) -> httpx2.Response:
        assert all(stream.closed for stream in streams)
        stream = _ControlledStream()
        streams.append(stream)
        return httpx2.Response(302, headers={"Location": request.url.path}, stream=stream)

    raw_client = httpx2.AsyncClient(follow_redirects=True, max_redirects=2, transport=httpx2.MockTransport(respond))
    async with aclosing(HttpxClientProxy(raw_client)) as client:
        request = replace(_get_request(), redirects=HttpRedirectPolicy.CLIENT_DEFAULT)
        with pytest.raises(HttpTransportError, match=r"^HTTP redirect limit exceeded$"):
            async with client.stream(request):
                pytest.fail("the redirect chain should have failed")

    assert len(streams) == 3
    assert all(stream.closed for stream in streams)


@pytest.mark.asyncio
async def test_proxy_maps_response_close_failure_to_neutral_error() -> None:
    class FailedCloseStream(_ControlledStream):
        async def aclose(self) -> None:
            raise httpx2.CloseError("private close failure")

    async def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=FailedCloseStream())

    async with aclosing(HttpxClientProxy(httpx2.AsyncClient(transport=httpx2.MockTransport(respond)))) as client:
        with pytest.raises(HttpTransportError, match=r"^HTTP request failed$"):
            async with client.stream(_get_request()) as response:
                assert await anext(response.aiter_bytes()) == b"first"


@pytest.mark.asyncio
async def test_proxy_maps_client_close_failure_to_neutral_error() -> None:
    class FailedCloseTransport(httpx2.AsyncBaseTransport):
        async def aclose(self) -> None:
            raise httpx2.WriteTimeout("private close failure")

    raw_client = httpx2.AsyncClient(transport=FailedCloseTransport())
    with pytest.raises(HttpTimeoutError, match=r"^HTTP request timed out$"):
        await HttpxClientProxy(raw_client).aclose()


async def _assert_completion_survives_cancellation(
    operation: Callable[[], Awaitable[None]], entered: asyncio.Event, release: asyncio.Event,
) -> None:
    async def run_operation() -> None:
        await operation()

    close = asyncio.create_task(run_operation())
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        close.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(close, timeout=2)


@pytest.mark.asyncio
async def test_proxy_completes_client_teardown_when_cancelled() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()

    class PausedTransport(httpx2.AsyncBaseTransport):
        async def aclose(self) -> None:
            entered.set()
            await release.wait()
            closed.set()

    raw_client = httpx2.AsyncClient(transport=PausedTransport())
    await _assert_completion_survives_cancellation(HttpxClientProxy(raw_client).aclose, entered, release)
    assert closed.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("close_fails", [False, True], ids=["close-success", "close-error"])
async def test_proxy_completes_response_teardown_after_partial_read_when_cancelled(
    close_fails: bool,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    class PausedStream(_ControlledStream):
        async def aclose(self) -> None:
            entered.set()
            await release.wait()
            self.closed = True
            if close_fails:
                raise httpx2.CloseError("private close failure")

    stream = PausedStream()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=stream)

    async with aclosing(HttpxClientProxy(httpx2.AsyncClient(transport=httpx2.MockTransport(respond)))) as client:
        async def read_partially() -> None:
            async with client.stream(_get_request()) as response:
                assert await anext(response.aiter_bytes()) == b"first"

        await _assert_completion_survives_cancellation(read_partially, entered, release)
    assert stream.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("read_fails", [False, True], ids=["end-of-stream", "read-error"])
async def test_proxy_completes_response_teardown_during_iteration_when_cancelled(
    read_fails: bool,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    class ClosingStream(_ControlledStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"first"
            if read_fails:
                raise httpx2.ReadTimeout("private timeout")

        async def aclose(self) -> None:
            entered.set()
            await release.wait()
            self.closed = True

    stream = ClosingStream()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=stream)

    async with aclosing(HttpxClientProxy(httpx2.AsyncClient(transport=httpx2.MockTransport(respond)))) as client:
        async def read_body() -> None:
            async with client.stream(_get_request()) as response:
                chunks = response.aiter_bytes()
                assert await anext(chunks) == b"first"
                await anext(chunks)

        await _assert_completion_survives_cancellation(read_body, entered, release)

    assert stream.closed


@pytest.mark.asyncio
async def test_redirect_hops_log_their_own_wire_span(caplog: pytest.LogCaptureFixture) -> None:
    sent: list[str] = []
    logged: list[str] = []

    def observe(record: logging.LogRecord) -> bool:
        if record.name == httpx2.__name__:
            logged.append(trace_headers()["traceparent"])
        return True

    async def respond(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.headers["traceparent"])
        assert "tracestate" not in request.headers and "baggage" not in request.headers
        if len(sent) == 1:
            return httpx2.Response(307, headers={"Location": "/another"})
        return httpx2.Response(302, headers={"Location": "https://other.example.test/"})

    request = replace(
        _get_request(), redirects=HttpRedirectPolicy.CLIENT_DEFAULT,
        headers={"Traceparent": "spoofed", "TraceState": "private", "Baggage": "private"},
    )
    raw = httpx2.AsyncClient(transport=httpx2.MockTransport(respond), follow_redirects=True)
    with operation_span("test"), caplog.at_level(logging.INFO, logger=httpx2.__name__), caplog.filtering(observe):
        parent = current_trace()
        assert parent is not None
        async with aclosing(HttpxClientProxy(raw)) as client, client.stream(request):
            assert current_trace() == parent
        assert sent == logged
        assert len(sent) == len(set(sent)) == 2
        assert all(value.split("-")[1] == parent.trace_id and value.split("-")[2] != parent.span_id for value in sent)


@pytest.mark.asyncio
async def test_signed_redirect_does_not_inherit_traceparent() -> None:
    sent: list[bool] = []

    async def respond(request: httpx2.Request) -> httpx2.Response:
        sent.append("traceparent" in request.headers)
        if len(sent) == 1:
            return httpx2.Response(307, headers={"Location": "/file?X-Amz-Signature=secret"})
        return httpx2.Response(200)

    raw = httpx2.AsyncClient(transport=httpx2.MockTransport(respond), follow_redirects=True)
    request = replace(_get_request(), redirects=HttpRedirectPolicy.CLIENT_DEFAULT)
    with operation_span("test"):
        async with aclosing(HttpxClientProxy(raw)) as client, client.stream(request):
            assert sent == [True, False]


@pytest.mark.asyncio
async def test_signed_authorization_headers_are_not_modified() -> None:
    headers = {"Authorization": "AWS4-HMAC-SHA256 signed", "Traceparent": "signed-value"}

    async def respond(request: httpx2.Request) -> httpx2.Response:
        assert all(request.headers[name] == value for name, value in headers.items())
        return httpx2.Response(200)

    raw = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    with operation_span("test"):
        async with aclosing(HttpxClientProxy(raw)) as client, client.stream(replace(_get_request(), headers=headers)):
            pass


def _get_request() -> HttpRequest:
    return HttpRequest(
        method="GET",
        url="https://api.example.test/items",
        headers={},
        query={},
        body=NoHttpBody(),
        timeout=ClientHttpTimeout.DEFAULT,
        redirects=HttpRedirectPolicy.DENY,
    )


@pytest.mark.asyncio
async def test_json_reader_does_not_forward_client_credentials() -> None:
    async def respond(request: httpx2.Request) -> httpx2.Response:
        assert "Authorization" not in request.headers
        assert "Cookie" not in request.headers
        assert "X-Api-Key" not in request.headers
        return httpx2.Response(200, content=b"{}")

    async with httpx2.AsyncClient(
        base_url="https://api.example.test",
        auth=("user", "token"),
        cookies={"session": "secret"},
        headers={"X-Api-Key": "inherited-secret"},
        transport=httpx2.MockTransport(respond),
    ) as client:
        response = await AsyncJsonHttpClient(
            HttpxClientProxy(client), limits=JsonHttpLimits(),
        ).get_json("/servers", params={})

    assert response == b"{}"


@pytest.mark.asyncio
async def test_json_reader_does_not_follow_redirects() -> None:
    hits: list[str] = []

    async def redirect(request: httpx2.Request) -> httpx2.Response:
        hits.append(request.url.host)
        return httpx2.Response(302, headers={"Location": "https://other.example.test"})

    async with httpx2.AsyncClient(
        base_url="https://api.example.test",
        follow_redirects=True,
        transport=httpx2.MockTransport(redirect),
    ) as client:
        with pytest.raises(HttpRequestError):
            await AsyncJsonHttpClient(
                HttpxClientProxy(client), limits=JsonHttpLimits(),
            ).get_json("/servers", params={})

    assert hits == ["api.example.test"]


@pytest.mark.asyncio
async def test_json_reader_rejects_unrequested_compression() -> None:
    async def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Accept-Encoding"] == "identity"
        return httpx2.Response(
            200, headers={"Content-Encoding": "gzip"}, content=gzip.compress(b"{}")
        )

    async with httpx2.AsyncClient(
        base_url="https://api.example.test", transport=httpx2.MockTransport(respond)
    ) as client:
        with pytest.raises(HttpRequestError, match="content encoding"):
            await AsyncJsonHttpClient(
                HttpxClientProxy(client), limits=JsonHttpLimits(),
            ).get_json("/servers", params={})


@pytest.mark.asyncio
async def test_json_reader_rejects_responses_larger_than_its_limit() -> None:
    async def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"{}")

    async with httpx2.AsyncClient(
        base_url="https://api.example.test", transport=httpx2.MockTransport(respond)
    ) as client:
        with pytest.raises(HttpRequestError, match="size limit"):
            await AsyncJsonHttpClient(
                HttpxClientProxy(client), limits=JsonHttpLimits(maximum_response_bytes=1)
            ).get_json("/servers", params={})


@pytest.mark.asyncio
async def test_httpx2_serializes_event_poll_parameters_on_the_wire() -> None:
    requests: list[httpx2.Request] = []

    async def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json=[])

    transport = httpx2.MockTransport(respond)
    async with aclosing(HttpxClientProxy(httpx2.AsyncClient(transport=transport, follow_redirects=True))) as client:
        assert await HttpProjectionEventReader('http://api.example.test/prefix/', client).list_after(42, 100) == []

    assert len(requests) == 1
    assert requests[0].url.path == '/prefix/system/events'
    assert dict(requests[0].url.params) == {'after_sequence': '42', 'limit': '100'}
