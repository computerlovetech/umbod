import ssl
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import AsyncIterator
from unittest.mock import Mock

import pytest
from pydantic import SecretStr, ValidationError

from umbod.core.invocation.failure_evidence import (
    InvocationExceptionEvidence,
    InvocationFailureOrigin,
    current_invocation_failure,
    invocation_failure_scope,
)
from umbod.core.connectors.openapi.execution import (
    AuthenticatedOutboundRequest,
    ExactHttpsDestinationPolicy,
    NoTrustedAuthorization,
    OutboundNetworkError,
    OutboundOperationTransport,
    OutboundPolicyError,
    OutboundRedirectError,
    OutboundRequest,
    OutboundTimeoutError,
    OutboundTlsError,
    OutboundTransportError,
    StreamingOutboundOperationAdapter,
    TrustedBearerAuthorization,
)
from umbod.core.network.http import (
    HttpRedirectPolicy,
    HttpRequest,
    HttpTimeoutError,
    HttpTlsError,
    HttpTransportError,
    JsonHttpBody,
    NoHttpBody,
)


class FakeStreamResponse:
    def __init__(self, status: int, headers: dict[str, str], chunks: tuple[bytes, ...]) -> None:
        self.status_code = status
        self.headers: Mapping[str, str] = headers
        self._chunks = chunks

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk


@asynccontextmanager
async def _response_context(
    response: FakeStreamResponse,
) -> AsyncIterator[FakeStreamResponse]:
    yield response


class RaisingAsyncHttpClient:
    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.calls = 0

    def stream(self, request: HttpRequest) -> AbstractAsyncContextManager[FakeStreamResponse]:
        self.calls += 1

        @asynccontextmanager
        async def raising_context() -> AsyncIterator[FakeStreamResponse]:
            raise self._error
            yield FakeStreamResponse(200, {}, ())

        return raising_context()

    async def aclose(self) -> None:
        return None


class RecordingAsyncHttpClient:
    def __init__(self, response: FakeStreamResponse) -> None:
        self.response = response
        self.calls: list[HttpRequest] = []

    def stream(self, request: HttpRequest) -> AbstractAsyncContextManager[FakeStreamResponse]:
        self.calls.append(request)
        return _response_context(self.response)

    async def aclose(self) -> None:
        return None


def _outbound_request(has_json_body: bool) -> OutboundRequest:
    return OutboundRequest(
        method="POST",
        url="https://api.example.test/items",
        headers={"x-trace": "trace"},
        json_body={"name": "item"},
        has_json_body=has_json_body,
        timeout_seconds=2.5,
        maximum_response_bytes=4,
        approved_hosts=("api.example.test",),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("has_json_body", [False, True])
async def test_outbound_transport_forwards_safe_request_arguments(has_json_body: bool) -> None:
    client = RecordingAsyncHttpClient(
        FakeStreamResponse(
            201,
            {
                "Content-Type": " Application/JSON; charset=utf-8 ",
                "ETag": "version",
                "Set-Cookie": "secret",
            },
            (b"1234", b"5"),
        )
    )

    response = await StreamingOutboundOperationAdapter(client).send(_outbound_request(has_json_body))

    assert response.status == 201
    assert response.content_type == "application/json"
    assert response.headers == {"etag": "version"}
    assert response.body == b"1234"
    assert response.truncated is True
    request, = client.calls
    assert request.method == "POST"
    assert request.url == "https://api.example.test/items"
    assert request.headers == {"x-trace": "trace"}
    assert request.query == {}
    assert request.body == (JsonHttpBody(value={"name": "item"}) if has_json_body else NoHttpBody())
    assert request.timeout == 2.5
    assert request.redirects is HttpRedirectPolicy.DENY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authorization,expected_headers",
    [
        (NoTrustedAuthorization(), {"x-trace": "trace"}),
        (TrustedBearerAuthorization(token=SecretStr("trusted-token")), {
            "x-trace": "trace", "Authorization": "Bearer trusted-token",
        }),
    ],
)
async def test_outbound_transport_only_applies_trusted_authorization(
    authorization: NoTrustedAuthorization | TrustedBearerAuthorization, expected_headers: dict[str, str],
) -> None:
    client = RecordingAsyncHttpClient(FakeStreamResponse(200, {}, (b"{}",)))
    request_data = _outbound_request(False).model_dump()
    request_data["headers"] = {
        "Authorization": "Bearer caller-token", "aUtHoRiZaTiOn": "untrusted", "x-trace": "trace",
    }
    request = AuthenticatedOutboundRequest(**request_data, authorization=authorization)

    await StreamingOutboundOperationAdapter(client).send(request)

    assert client.calls[0].headers == expected_headers


@pytest.mark.asyncio
async def test_outbound_transport_denies_destination_without_streaming() -> None:
    client = RecordingAsyncHttpClient(FakeStreamResponse(200, {}, (b"secret",)))
    request = _outbound_request(False).model_copy(
        update={"url": "http://api.example.test/private?token=query-canary"}
    )

    with pytest.raises(OutboundPolicyError, match=r"^destination_denied$") as caught:
        await StreamingOutboundOperationAdapter(client).send(request)

    assert client.calls == []
    assert "query-canary" not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [300, 301, 302, 307, 308, 399])
async def test_outbound_transport_denies_every_redirect_before_consuming_body(status: int) -> None:
    response = FakeStreamResponse(status, {}, (b"upstream-body-canary",))
    response.aiter_bytes = Mock(side_effect=AssertionError("body consumed"))

    with pytest.raises(OutboundRedirectError, match=r"^redirect_denied$"):
        await StreamingOutboundOperationAdapter(RecordingAsyncHttpClient(response)).send(
            _outbound_request(False)
        )

    response.aiter_bytes.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_error,expected_error",
    [
        (HttpTimeoutError("url-query-canary"), OutboundTimeoutError),
        (HttpTimeoutError("body-canary"), OutboundTimeoutError),
        (HttpTimeoutError("credential-canary"), OutboundTimeoutError),
        (HttpTimeoutError("header-canary"), OutboundTimeoutError),
        (HttpTransportError("raw-upstream-canary"), OutboundNetworkError),
        (HttpTransportError("certificate-path-canary"), OutboundNetworkError),
        (HttpTlsError("tls-canary"), OutboundTlsError),
    ],
)
async def test_outbound_transport_maps_neutral_http_errors_to_stable_codes(
    source_error: HttpTransportError, expected_error: type[OutboundTransportError]
) -> None:
    with invocation_failure_scope():
        transport: OutboundOperationTransport = StreamingOutboundOperationAdapter(
            RaisingAsyncHttpClient(source_error)
        )
        request = _outbound_request(False)
        with pytest.raises(expected_error) as caught:
            await transport.send(request)
        evidence = current_invocation_failure()

    assert isinstance(evidence, InvocationExceptionEvidence)
    assert evidence.origin == InvocationFailureOrigin.OPENAPI
    assert evidence.exception_type == type(source_error).__qualname__
    assert "raising_context" in evidence.stacktrace
    assert "canary" not in evidence.stacktrace
    assert str(caught.value) == expected_error.code
    assert caught.value.__cause__ is None
    for canary in (
        "url-query-canary",
        "body-canary",
        "credential-canary",
        "header-canary",
        "certificate-path-canary",
        "raw-upstream-canary",
        "tls-canary",
    ):
        assert canary not in str(caught.value)
        assert canary not in repr(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tls_error", [ssl.SSLError("tls-canary"), ssl.CertificateError("certificate-canary")]
)
async def test_outbound_tls_failure_captures_underlying_cause_as_evidence(
    tls_error: ssl.SSLError,
) -> None:
    with invocation_failure_scope():
        try:
            raise tls_error
        except ssl.SSLError as cause:
            try:
                raise HttpTlsError("connect-canary") from cause
            except HttpTlsError as source_error:
                transport = StreamingOutboundOperationAdapter(RaisingAsyncHttpClient(source_error))
                with pytest.raises(OutboundTlsError, match=r"^outbound_tls_failed$") as caught:
                    await transport.send(_outbound_request(False))
        evidence = current_invocation_failure()

    assert isinstance(evidence, InvocationExceptionEvidence)
    assert evidence.origin == InvocationFailureOrigin.OPENAPI
    assert evidence.exception_type == type(tls_error).__qualname__
    assert "canary" not in evidence.stacktrace
    assert caught.value.__cause__ is None
    assert "canary" not in repr(caught.value)


@pytest.mark.asyncio
async def test_outbound_transport_preserves_typed_errors() -> None:
    source_error = OutboundRedirectError()
    with pytest.raises(OutboundRedirectError) as caught:
        await StreamingOutboundOperationAdapter(RaisingAsyncHttpClient(source_error)).send(
            _outbound_request(False)
        )
    assert caught.value is source_error


@pytest.mark.asyncio
async def test_outbound_transport_strips_all_forbidden_headers_case_insensitively() -> None:
    forbidden = (
        "authorization",
        "cookie",
        "proxy-authorization",
        "host",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
    )
    headers = {name.swapcase(): "credential-canary" for name in forbidden} | {"X-Safe": "safe"}
    client = RecordingAsyncHttpClient(FakeStreamResponse(200, {}, ()))

    transport: OutboundOperationTransport = StreamingOutboundOperationAdapter(client)
    await transport.send(_outbound_request(False).model_copy(update={"headers": headers}))

    assert client.calls[0].headers == {"X-Safe": "safe"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers,expected_content_type",
    [
        ({}, ""),
        ({"Content-Type": "application/json"}, "application/json"),
        ({"CONTENT-TYPE": " Text/Plain ; Charset=UTF-8 "}, "text/plain"),
    ],
)
async def test_outbound_transport_normalizes_content_type(
    headers: dict[str, str], expected_content_type: str
) -> None:
    response = await StreamingOutboundOperationAdapter(
        RecordingAsyncHttpClient(FakeStreamResponse(200, headers, ()))
    ).send(_outbound_request(False))
    assert response.content_type == expected_content_type


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunks,expected_body,expected_truncated",
    [
        ((b"1234",), b"1234", False),
        ((b"12345",), b"1234", True),
        ((b"12", b"345"), b"1234", True),
        ((), b"", False),
        ((b"",), b"", False),
    ],
)
async def test_outbound_transport_enforces_response_limit(
    chunks: tuple[bytes, ...], expected_body: bytes, expected_truncated: bool
) -> None:
    response = await StreamingOutboundOperationAdapter(
        RecordingAsyncHttpClient(FakeStreamResponse(200, {}, chunks))
    ).send(_outbound_request(False))
    assert response.body == expected_body
    assert response.truncated is expected_truncated


@pytest.mark.asyncio
async def test_outbound_transport_returns_only_allowlisted_normalized_response_headers() -> None:
    expected_headers = {
        "cache-control": "cache-control",
        "content-language": "content-language",
        "etag": "etag",
        "expires": "expires",
        "last-modified": "last-modified",
        "retry-after": "retry-after",
    }
    headers = {name.swapcase(): value for name, value in expected_headers.items()} | {
        "Set-Cookie": "credential-canary",
        "Content-Type": "text/plain",
        "X-Unexpected": "unexpected-canary",
    }
    transport: OutboundOperationTransport = StreamingOutboundOperationAdapter(
        RecordingAsyncHttpClient(FakeStreamResponse(200, headers, ()))
    )
    response = await transport.send(_outbound_request(False))
    assert response.headers == expected_headers


def test_destination_policy_normalizes_an_exact_approved_https_host() -> None:
    result = ExactHttpsDestinationPolicy().validate(
        "https://Api.Example.Test:443/items?limit=1", ("API.Example.Test",),
    )
    assert result == "https://api.example.test:443/items?limit=1"


@pytest.mark.parametrize("host,url_host", [("127.0.0.1", "127.0.0.1"), ("::1", "[::1]")])
def test_destination_policy_rejects_ip_literals_for_destinations_and_approvals(host: str, url_host: str) -> None:
    policy = ExactHttpsDestinationPolicy()
    with pytest.raises(ValueError, match=r"^IP literal is forbidden$"):
        policy.validate(f"https://{url_host}", ("api.example.test",))
    with pytest.raises(ValueError, match=r"^Approved host is malformed$"):
        policy.validate("https://api.example.test", (host,))


@pytest.mark.parametrize(
    "url,approved_hosts,expected_message",
    [
        ("https://api.example.test", (), "At least one approved host is required"),
        ("https://api.example.test", ("",), "Approved host is malformed"),
        ("https://api.example.test", ("*.example.test",), "Approved host is malformed"),
        ("https://api.example.test", ("api.example.test/path",), "Approved host is malformed"),
        ("https://sub.api.example.test", ("api.example.test",), "Destination host is not approved"),
        ("https://user@api.example.test", ("api.example.test",), "Destination userinfo is forbidden"),
        ("https://api.example.test/path#fragment", ("api.example.test",), "Destination fragment is forbidden"),
        ("http://api.example.test", ("api.example.test",), "Destination must use HTTPS"),
        ("https://api.example.test:444", ("api.example.test",), "Destination must use the default HTTPS port"),
        ("https://localhost", ("localhost",), "Approved host is malformed"),
        ("https://internal", ("internal",), "Approved host is malformed"),
        ("https://api.example.test.", ("api.example.test",), "Destination trailing dot is forbidden"),
        ("https://éxample.test", ("éxample.test",), "Approved host is malformed"),
        ("https://api.example.test", ("other.example.test",), "Destination host is not approved"),
    ],
)
def test_destination_policy_rejects_unsafe_or_non_exact_hosts(
    url: str, approved_hosts: tuple[str, ...], expected_message: str,
) -> None:
    with pytest.raises(ValueError, match=rf"^{expected_message}$"):
        ExactHttpsDestinationPolicy().validate(url, approved_hosts)


def test_outbound_request_rejects_non_positive_response_limit() -> None:
    with pytest.raises(ValidationError):
        OutboundRequest(
            method="GET",
            url="https://api.example.test",
            headers={},
            json_body={},
            has_json_body=False,
            timeout_seconds=1.0,
            maximum_response_bytes=0,
            approved_hosts=("api.example.test",),
        )
