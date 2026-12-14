import asyncio
import socket
import ssl
from base64 import b64encode
from pathlib import Path
from typing import cast

import pytest
from pydantic import SecretStr
from umbod_sdk.connectors.api.http import (
    HttpBinaryRequest,
    HttpFormRequest,
    HttpJsonRequest,
    HttpMultipartRequest,
    HttpPolicyDenied,
    HttpRequest,
    HttpRequestBoundary,
    HttpTransport,
    RawHttpResponse,
)

from tests.support.portable_https import ControlledNetwork
from umbod.core.connectors.http_authorization import (
    NoTrustedAuthorization,
    TrustedAuthorization,
    TrustedBearerAuthorization,
    TrustedHeaderAuthorization,
)
from umbod.core.connectors.portable import PortableHttpAccess
from umbod.infrastructure.portable_connectors.https import BoundPortableHttpsTransport, PortableHttpsDestination
from umbod.infrastructure.portable_connectors.offline import open_portable_tool_runtime


_HOST = "api.example.test"
_CREDENTIAL = "host-only-token"
_BOUNDARY = "a1" * 24
_PUBLIC_IPV4 = "8.8.8.8"
_PUBLIC_IPV6 = "2606:4700:4700::1111"


async def authorize() -> TrustedBearerAuthorization:
    return TrustedBearerAuthorization(
        token=SecretStr(_CREDENTIAL), protected_values=(SecretStr("oauth-client"), SecretStr("oauth-secret")),
    )


@pytest.fixture
def transport() -> HttpTransport:
    return BoundPortableHttpsTransport({"api": PortableHttpsDestination(_HOST, authorize)})


def test_destination_repr_hides_the_credential_resolver() -> None:
    assert "authorize" not in repr(PortableHttpsDestination(_HOST, authorize))


@pytest.mark.parametrize("host", [
    "127.0.0.1", "127.1", "0x7f.0x1", "https://api.example.test", "api.example.test:443", "api.example.test.",
])
def test_destination_rejects_noncanonical_hosts(host: str) -> None:
    with pytest.raises(ValueError, match="Invalid portable HTTPS host"):
        PortableHttpsDestination(host, authorize)


@pytest.mark.asyncio
async def test_transport_rejects_header_unsafe_credentials_without_disclosing_them(network: ControlledNetwork) -> None:
    async def unsafe_credential() -> TrustedBearerAuthorization:
        return TrustedBearerAuthorization(token=SecretStr("not-for-logs\r\n"))

    transport = BoundPortableHttpsTransport({"api": PortableHttpsDestination(_HOST, unsafe_credential)})
    with pytest.raises(HttpPolicyDenied) as failure:
        await transport.send(HttpRequest("api", "GET", (), (), "status"))
    assert "not-for-logs" not in str(failure.value)
    assert not network.writers[0].writes


@pytest.mark.asyncio
async def test_revocation_discovered_after_tls_prevents_request_write(network: ControlledNetwork) -> None:
    async def revoked_after_tls() -> TrustedAuthorization:
        assert len(network.attempts) == 1
        raise HttpPolicyDenied("Revoked during connection establishment")

    transport = BoundPortableHttpsTransport({"api": PortableHttpsDestination(_HOST, revoked_after_tls)})
    with pytest.raises(HttpPolicyDenied):
        await transport.send(HttpRequest("api", "GET", (), (), "status"))
    [writer] = network.writers
    assert not writer.writes
    assert writer.aborted


@pytest.mark.parametrize("method", ["GET", "DELETE", "HEAD"])
@pytest.mark.asyncio
async def test_bodyless_requests_use_bound_host_and_one_vetted_ip_with_verified_tls(
    method: str, transport: HttpTransport, network: ControlledNetwork, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:8080")
    network.answers = (_PUBLIC_IPV6, _PUBLIC_IPV4)
    mode = "status" if method == "HEAD" else "json"
    response = await transport.send(HttpRequest("api", method, ("a;b@c", "🌐"), (("q", "a&b"), ("q", "#+%")), mode))

    assert response == RawHttpResponse(200, b"" if method == "HEAD" else b"{}")
    assert network.lookups == [(_HOST + ".", 443, socket.SOCK_STREAM)]
    [attempt] = network.attempts
    assert (attempt.address, attempt.port, attempt.hostname) == (_PUBLIC_IPV6, 443, _HOST)
    assert (attempt.family, attempt.flags) == (socket.AF_INET6, socket.AI_NUMERICHOST)
    assert attempt.tls.check_hostname and attempt.tls.verify_mode == ssl.CERT_REQUIRED
    [writer] = network.writers
    assert writer.writes == [
        method.encode("ascii") + b" /a%3Bb%40c/%F0%9F%8C%90?q=a%26b&q=%23%2B%25 HTTP/1.1\r\n"
        b"Host: api.example.test\r\nAuthorization: Bearer host-only-token\r\n"
        b"Accept-Encoding: identity\r\nConnection: close\r\n\r\n"
    ]
    assert writer.aborted


@pytest.mark.parametrize("authentication_type", ["none", "bearer"])
@pytest.mark.asyncio
async def test_monty_receives_neither_host_authentication_nor_upstream_headers(
    authentication_type: str, network: ControlledNetwork,
) -> None:
    async def authorize_configured_mode() -> TrustedAuthorization:
        return await authorize() if authentication_type == "bearer" else NoTrustedAuthorization()

    fixture = Path(__file__).with_name("fixtures") / "issue_tracker.py"
    source = fixture.read_text(encoding="utf-8").replace(
        '    return await context.request(\n',
        '    assert configuration == {"project": "support"}\n    return await context.request(\n',
    ).replace('{"type": "array", "items": {"type": "integer"}}', '{"type": "object"}')
    configuration = {"project": "support"}
    transport = BoundPortableHttpsTransport({"tracker": PortableHttpsDestination(_HOST, authorize_configured_mode)})
    access = PortableHttpAccess(frozenset({"tracker"}))
    network.response = (
        b"HTTP/1.1 200 OK\r\nAuthorization: Bearer unexpected-token\r\nContent-Length: 2\r\n\r\n{}"
    )
    async with open_portable_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        assert not (await runtime.check_configuration(prepared, configuration)).valid
        assert not network.attempts

        result = await runtime.invoke_tool_with_transport(prepared, "read", configuration, {}, access, transport)

        assert result == {"status": 200, "body": {"kind": "json", "value": {}}}
        [writer] = network.writers
        wire = b"".join(writer.writes)
        if authentication_type == "bearer":
            assert f"Authorization: Bearer {_CREDENTIAL}\r\n".encode() in wire
            echoed = b'{"value":"\\u0068ost-only-token"}'
            network.response = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(echoed) + echoed
            rejected = await runtime.invoke_tool_with_transport(prepared, "read", configuration, {}, access, transport)
            assert rejected == {"error": "transport_error"}
        else:
            assert b"authorization:" not in wire.lower()
        assert writer.aborted


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
@pytest.mark.asyncio
async def test_bodyless_write_sends_zero_bytes_without_json_content_type(
    method: str, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    request = HttpRequest("api", method, ("records", "close"), (), "status")
    assert await transport.send(request) == RawHttpResponse(200, b"")
    [writer] = network.writers
    headers, body = b"".join(writer.writes).split(b"\r\n\r\n", 1)
    assert headers.startswith(method.encode("ascii") + b" /records/close HTTP/1.1\r\n")
    assert b"content-length: 0" in headers.lower().split(b"\r\n")
    assert b"content-type:" not in headers.lower()
    assert body == b""


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
@pytest.mark.parametrize("fields, encoded", [
    ({}, b""),
    ({"name": "a+b & café", "tag": ["x=y", ""]}, b"name=a%2Bb+%26+caf%C3%A9&tag=x%3Dy&tag="),
])
@pytest.mark.asyncio
async def test_form_write_uses_the_declared_media_type_even_for_an_empty_form(
    method: str, fields: dict[str, str | list[str]], encoded: bytes, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    boundary = HttpRequestBoundary(
        targets={"api": "Update records"}, transport=transport,
        operations={"update": {
            "method": method, "target": "api", "path": ["records"], "request_encoding": "form",
            "request_schema": {
                "type": "object", "additionalProperties": False,
                "properties": {"name": {"type": "string"}, "tag": {"type": "array", "items": {"type": "string"}}},
            },
        }},
    )
    result = await boundary.dispatch({"operation": "update", "path": {}, "query": {}, "form_body": fields})

    assert result == {"status": 200, "body": {"kind": "no_content"}}
    [writer] = network.writers
    headers, body = b"".join(writer.writes).split(b"\r\n\r\n", 1)
    assert headers.startswith(method.encode("ascii") + b" /records HTTP/1.1\r\n")
    assert b"Authorization: Bearer host-only-token" in headers.split(b"\r\n")
    assert b"Content-Type: application/x-www-form-urlencoded" in headers.split(b"\r\n")
    assert f"Content-Length: {len(encoded)}".encode("ascii") in headers.split(b"\r\n")
    assert body == encoded


@pytest.mark.parametrize("payload", [b"", b"\x00\x01\xff", b"\xff" * 1048576], ids=["empty", "binary", "limit"])
@pytest.mark.asyncio
async def test_chunked_binary_download_can_be_forwarded_without_reencoding_on_the_wire(
    payload: bytes, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    boundary = HttpRequestBoundary(targets={"api": "Documents"}, transport=transport, operations={
        "download": {
            "method": "GET", "target": "api", "path": ["source"], "response_media_type": "application/pdf",
            "response_headers": ["ETag"],
        },
        "upload": {
            "method": "PUT", "target": "api", "path": ["copy"], "request_encoding": "binary",
            "request_media_type": "application/pdf",
        },
    })
    chunk = b"%x\r\n%s\r\n" % (len(payload), payload) if payload else b""
    network.response = (
        b"HTTP/1.1 103 Early Hints\r\nContent-Type: text/plain\r\n\r\n"
        b'HTTP/1.1 200 OK\r\nContent-Type: Application/PDF; version="1.7"\r\nETag: "abc"\r\n'
        b"Transfer-Encoding: chunked\r\nContent-Encoding: identity\r\n\r\n"
        + chunk + b"0\r\nContent-Type: text/plain\r\n\r\n"
    )
    result = await boundary.dispatch({"operation": "download", "path": {}, "query": {}})
    assert result == {
        "status": 200, "headers": {"ETag": '"abc"'},
        "body": {"kind": "binary", "media_type": "application/pdf", "size": len(payload),
                 "value": b64encode(payload).decode("ascii")},
    }
    network.response = b"HTTP/1.1 204 No Content\r\n\r\n"
    assert await boundary.dispatch({
        "operation": "upload", "path": {}, "query": {}, "binary_body": result["body"]["value"],
    }) == {"status": 204, "body": {"kind": "no_content"}}
    [download, upload] = network.writers
    assert download.aborted and upload.aborted
    [wire] = upload.writes
    assert wire == (
        b"PUT /copy HTTP/1.1\r\nHost: api.example.test\r\nAuthorization: Bearer host-only-token\r\n"
        b"Accept-Encoding: identity\r\nConnection: close\r\nContent-Type: application/pdf\r\n"
        b"Content-Length: %d\r\n\r\n" % len(payload) + payload
    )


@pytest.mark.asyncio
async def test_multipart_upload_frames_utf8_fields_and_raw_files_with_host_boundary(
    transport: HttpTransport, network: ControlledNetwork,
) -> None:
    boundary = HttpRequestBoundary(targets={"api": "Documents"}, transport=transport, operations={
        "upload": {
            "method": "POST", "target": "api", "path": ["documents"], "request_encoding": "multipart",
            "file_fields": {"document": "application/pdf", "extra": "application/octet-stream"},
            "request_schema": {
                "type": "object", "additionalProperties": False,
                "properties": {"tag": {"type": "array", "items": {"type": "string"}}},
            },
        },
    })
    result = await boundary.dispatch({
        "operation": "upload", "path": {}, "query": {},
        "multipart_body": {
            "fields": {"tag": ["café", "b"]},
            "files": {"document": {"filename": "a.pdf", "base64": "AAH/"}, "extra": {"filename": "b", "base64": ""}},
        },
    })
    assert result == {"status": 200, "body": {"kind": "no_content"}}
    [writer] = network.writers
    [wire] = writer.writes
    headers, body = wire.split(b"\r\n\r\n", 1)
    [content_type] = [line for line in headers.split(b"\r\n") if line.lower().startswith(b"content-type:")]
    prefix = b"Content-Type: multipart/form-data; boundary="
    assert content_type.startswith(prefix)
    delimiter = b"--" + content_type.removeprefix(prefix)
    assert f"Content-Length: {len(body)}".encode("ascii") in headers.split(b"\r\n")
    assert body.split(delimiter) == [
        b"",
        b'\r\nContent-Disposition: form-data; name="tag"\r\n\r\ncaf\xc3\xa9\r\n',
        b'\r\nContent-Disposition: form-data; name="tag"\r\n\r\nb\r\n',
        b'\r\nContent-Disposition: form-data; name="document"; filename="a.pdf"\r\n'
        b'Content-Type: application/pdf\r\n\r\n\x00\x01\xff\r\n',
        b'\r\nContent-Disposition: form-data; name="extra"; filename="b"\r\n'
        b'Content-Type: application/octet-stream\r\n\r\n\r\n',
        b"--\r\n",
    ]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
@pytest.mark.asyncio
async def test_json_request_writes_byte_length_and_host_authorization(
    method: str, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    body = '{"name":"café"}'.encode("utf-8")
    request = HttpJsonRequest("api", method, ("records", "café"), (("tag", "a&b"), ("tag", "#")), "status", body)

    assert await transport.send(request) == RawHttpResponse(200, b"")
    assert network.lookups == [(_HOST + ".", 443, socket.SOCK_STREAM)]
    [attempt] = network.attempts
    assert (attempt.address, attempt.port, attempt.hostname) == (_PUBLIC_IPV4, 443, _HOST)
    [writer] = network.writers
    assert b"".join(writer.writes) == (
        method.encode("ascii") + b" /records/caf%C3%A9?tag=a%26b&tag=%23 HTTP/1.1\r\n"
        b"Host: api.example.test\r\nAuthorization: Bearer host-only-token\r\n"
        b"Accept-Encoding: identity\r\nConnection: close\r\n"
        b"Content-Type: application/json\r\nContent-Length: 16\r\n\r\n" + body
    )
    assert writer.aborted


@pytest.mark.parametrize("body, etag", [
    (b'"host-only-\\u0074oken"', b'"safe"'), (b'"second-\\u0074oken"', b'"safe"'),
    (b'"safe"', b'"host-only-token"'), (b'"safe"', b'"second-token"'),
])
@pytest.mark.asyncio
async def test_mapped_tokens_are_injected_only_on_the_wire(network: ControlledNetwork, body: bytes, etag: bytes) -> None:
    async def authorize_header() -> TrustedHeaderAuthorization:
        return TrustedHeaderAuthorization(tokens={
            "X-API-Key": SecretStr(_CREDENTIAL), "X-API-Secret": SecretStr("second-token"),
        })

    transport = BoundPortableHttpsTransport({"api": PortableHttpsDestination(_HOST, authorize_header)})
    boundary = HttpRequestBoundary(targets={"api": "List records"}, transport=transport, operations={
        "list": {"target": "api", "method": "GET", "path": ["records"], "headers": {
            "X-API-Key": {"source": "token"}, "X-API-Secret": {"source": "token", "slot": "secret"},
            "X-Version": {"type": "string", "const": "v1"},
            "X-Request-ID": {"type": "string"},
        }, "response_headers": ["ETag"], "response_schema": {"type": "string"}},
    })
    request = {"operation": "list", "path": {}, "query": {}, "headers": {"X-Request-ID": "abc"}}
    network.response = b"HTTP/1.1 200 OK\r\nETag: %s\r\nContent-Length: %d\r\n\r\n%s" % (etag, len(body), body)
    assert await boundary.dispatch(request) == {"error": "transport_error"}
    [writer] = network.writers
    [wire] = writer.writes
    assert b"X-API-Key: host-only-token\r\n" in wire
    assert b"X-API-Secret: second-token\r\n" in wire
    assert b"X-Version: v1\r\n" in wire
    assert b"X-Request-ID: abc\r\n" in wire
    assert b"Authorization:" not in wire


@pytest.mark.asyncio
async def test_header_token_echo_check_does_not_match_json_syntax(network: ControlledNetwork) -> None:
    async def authorize_header() -> TrustedHeaderAuthorization:
        return TrustedHeaderAuthorization(tokens={"X-API-Key": SecretStr('"')})

    transport = BoundPortableHttpsTransport({"api": PortableHttpsDestination(_HOST, authorize_header)})
    request = HttpRequest("api", "GET", (), (), "json", token_headers=(("default", "X-API-Key"),))
    body = b'{"value":true}'
    network.response = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
    assert await transport.send(request) == RawHttpResponse(200, body)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["", "X-Other"])
async def test_transport_refuses_mismatched_mapped_credentials(name: str, network: ControlledNetwork) -> None:
    async def authorize_header() -> TrustedHeaderAuthorization:
        return TrustedHeaderAuthorization(tokens={"X-API-Key": SecretStr(_CREDENTIAL)})

    transport = BoundPortableHttpsTransport({"api": PortableHttpsDestination(_HOST, authorize_header)})
    with pytest.raises(HttpPolicyDenied):
        await transport.send(HttpRequest("api", "GET", (), (), "status", token_headers=(("default", name),) if name else ()))
    assert not network.writers[0].writes


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [
    (("hOsT", "invalid"),), (("Authorization", "invalid"),), (("X-Test", "a\r\nb"),),
    (("X-Version", "v1"), ("x-version", "v2")), (("X-API-Key", "invalid"),),
])
async def test_transport_denies_invalid_headers_before_dns(
    headers: tuple[tuple[str, str], ...], network: ControlledNetwork, transport: HttpTransport,
) -> None:
    with pytest.raises(HttpPolicyDenied):
        await transport.send(HttpRequest("api", "GET", (), (), "status", headers=headers))
    assert not network.lookups


class DerivedBinaryRequest(HttpBinaryRequest):
    pass


class DerivedMultipartRequest(HttpMultipartRequest):
    pass


def _multipart_wire(boundary: str, data: bytes) -> bytes:
    delimiter = b"--" + boundary.encode("ascii")
    return (
        delimiter + b'\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
        b"Content-Type: application/pdf\r\n\r\n" + data + b"\r\n" + delimiter + b"--\r\n"
    )


@pytest.mark.parametrize("boundary", ["A" * 48, "0" * 47, "g" * 48, "0" * 49, "0" * 40 + "\r\nX: bad"])
@pytest.mark.asyncio
async def test_multipart_boundary_must_be_host_format_before_dns(
    boundary: str, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    request = HttpMultipartRequest("api", "POST", (), (), "status", _multipart_wire(boundary, b"x"), boundary)
    with pytest.raises(HttpPolicyDenied):
        await transport.send(request)
    assert not network.lookups


@pytest.mark.parametrize("request_value", [
    HttpRequest("api", "HEAD", (), (), "binary"),
    HttpBinaryRequest("api", "GET", (), (), "status", b"", "application/pdf"),
    HttpBinaryRequest("api", "PUT", (), (), "status", b"", "application/pdf\r\nHost: injected"),
    HttpBinaryRequest("api", "PUT", (), (), "status", b"", "multipart/form-data"),
    HttpBinaryRequest("api", "PUT", (), (), "status", b"", cast(str, b"application/pdf")),
    HttpBinaryRequest("api", "PUT", (), (), "status", b"x" * 1048577, "application/pdf"),
    HttpBinaryRequest("api", "PUT", (), (), "status", cast(bytes, bytearray()), "application/pdf"),
    DerivedBinaryRequest("api", "PUT", (), (), "status", b"", "application/pdf"),
    HttpMultipartRequest("api", "DELETE", (), (), "status", _multipart_wire(_BOUNDARY, b""), _BOUNDARY),
    HttpMultipartRequest("api", "POST", (), (), "status", b"", _BOUNDARY),
    HttpMultipartRequest("api", "POST", (), (), "status", _multipart_wire("b" * 48, b""), _BOUNDARY),
    HttpMultipartRequest("api", "POST", (), (), "status", b"x", cast(str, b"abc")),
    HttpMultipartRequest("api", "POST", (), (), "status", _multipart_wire(_BOUNDARY, b"x" * 1048576), _BOUNDARY),
    HttpMultipartRequest("api", "POST", (), (), "status", cast(bytes, bytearray(_multipart_wire(_BOUNDARY, b""))), _BOUNDARY),
    DerivedMultipartRequest("api", "POST", (), (), "status", _multipart_wire(_BOUNDARY, b""), _BOUNDARY),
], ids=[
    "head-download", "get-binary", "content-type-injection", "multipart-as-binary", "bytes-media-type",
    "oversized-binary", "mutable-binary", "derived-binary", "delete-multipart", "empty-multipart",
    "mismatched-boundary", "bytes-boundary", "oversized-multipart", "mutable-multipart", "derived-multipart",
])
@pytest.mark.asyncio
async def test_invalid_transfers_are_denied_before_dns(
    request_value: HttpRequest, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    with pytest.raises(HttpPolicyDenied, match=r"^Portable HTTPS request denied$") as failure:
        await transport.send(request_value)
    assert failure.value.__context__ is None
    assert not network.lookups
    assert not network.attempts


class DerivedRequest(HttpRequest):
    pass


class DerivedJsonRequest(HttpJsonRequest):
    pass


@pytest.mark.parametrize("request_value", [
    HttpRequest("missing", "GET", (), (), "status"),
    HttpRequest("api", "HEAD", (), (), "json"),
    HttpRequest("api", "OPTIONS", (), (), "status"),
    HttpJsonRequest("api", "GET", (), (), "status", b"{}"),
    HttpJsonRequest("api", "DELETE", (), (), "status", b"{}"),
    HttpJsonRequest("api", "HEAD", (), (), "status", b"{}"),
    HttpJsonRequest("api", "OPTIONS", (), (), "status", b"{}"),
    HttpFormRequest("api", "DELETE", (), (), "status", b"x=1"),
    HttpFormRequest("api", "GET", (), (), "status", b""),
    HttpFormRequest("api", "POST", (), (), "status", b"x=" + b"a" * 1048575),
    HttpFormRequest("api", "PUT", (), (), "status", cast(bytes, bytearray(b"x=1"))),
    DerivedRequest("api", "DELETE", (), (), "status"),
    DerivedJsonRequest("api", "PUT", (), (), "status", b"{}"),
    HttpJsonRequest("api", "PATCH", (), (), "status", cast(bytes, bytearray(b"{}"))),
    HttpJsonRequest("api", "POST", (), (), "status", b""),
    HttpJsonRequest("api", "POST", (), (), "status", b'"' + b"x" * (1048576 - 1) + b'"'),
    HttpRequest("api", "GET", ("..",), (), "status"),
    HttpRequest("api", "GET", ("embedded/slash",), (), "status"),
    HttpRequest("api", "GET", ("literal%",), (), "status"),
    HttpRequest("api", "GET", ("é" * 1025,), (), "status"),
    HttpRequest("api", "GET", (), (("q", "é" * 700),), "status"),
    HttpRequest("api", "GET", (), (("q", "value"),) * 33, "status"),
    HttpRequest("api", "GET", (), (("", "value"),), "status"),
    HttpRequest("api", "GET", (), cast(tuple[tuple[str, str], ...], (("only-key",),)), "status"),
    HttpRequest("api", "GET", ("\ud800",), (), "status"),
    HttpRequest("api", "GET", (), (("q", "\ud800"),), "status"),
    HttpRequest("api", "GET", (), (), "unsupported"),
    HttpJsonRequest("api", "POST", ("invalid/path",), (), "status", b"{}"),
], ids=[
    "missing-target", "head-json-response",
    "unsupported-bodyless-method", "get-with-body", "delete-with-body", "head-with-body", "unsupported-json-method",
    "delete-form", "get-empty-form", "oversize-form", "mutable-form",
    "derived-request", "derived-json-request", "mutable-body",
    "empty-post-body", "oversized-post-body", "dot-segment", "embedded-slash", "literal-percent",
    "oversized-utf8-path", "oversized-encoded-query", "too-many-query-pairs", "empty-query-key", "malformed-query-pair",
    "unencodable-path", "unencodable-query", "unsupported-response-mode", "invalid-post-path",
])
@pytest.mark.asyncio
async def test_denied_requests_never_resolve_or_connect(
    request_value: HttpRequest, network: ControlledNetwork,
) -> None:
    async def unexpected_credential_lookup() -> TrustedAuthorization:
        pytest.fail("Denied requests must not look up credentials")

    transport = BoundPortableHttpsTransport({"api": PortableHttpsDestination(_HOST, unexpected_credential_lookup)})
    with pytest.raises(HttpPolicyDenied, match=r"^Portable HTTPS request denied$") as failure:
        await transport.send(request_value)

    assert failure.value.__context__ is None
    assert not network.lookups
    assert not network.attempts


@pytest.mark.parametrize("blocked", ["10.0.0.1", "239.1.2.3", "::ffff:8.8.8.8", "64:ff9b::a00:1"])
@pytest.mark.asyncio
async def test_resolution_is_fresh_and_any_nonpublic_answer_blocks_connection(
    blocked: str, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    request = HttpRequest("api", "GET", (), (), "status")
    assert await transport.send(request) == RawHttpResponse(200, b"")
    network.answers = (_PUBLIC_IPV4, blocked)

    with pytest.raises(HttpPolicyDenied):
        await transport.send(request)

    assert len(network.lookups) == 2
    assert len(network.attempts) == 1


@pytest.mark.parametrize("names", [("Set-Cookie",), ("ETag", "etag"), ("Authorization",)])
@pytest.mark.asyncio
async def test_disallowed_response_headers_fail_before_dns(
    names: tuple[str, ...], transport: HttpTransport, network: ControlledNetwork,
) -> None:
    with pytest.raises(HttpPolicyDenied):
        await transport.send(HttpRequest("api", "GET", (), (), "status", response_headers=names))
    assert not network.lookups


@pytest.mark.parametrize("method, status", [("HEAD", 200), ("GET", 204), ("GET", 429), ("GET", 503)])
@pytest.mark.asyncio
async def test_selected_headers_are_available_without_response_body(
    method: str, status: int, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.response = (
        b"HTTP/1.1 103 Early Hints\r\nLink: <ignored>\r\n\r\n"
        b"HTTP/1.1 %d Response\r\nrETry-AfTer: 60\r\nSet-Cookie: private\r\nX-Other: \xff\r\n\r\n" % status
    )
    boundary = HttpRequestBoundary(targets={"api": "service"}, transport=transport, operations={
        "check": {"method": method, "target": "api", "path": ["items"], "response_headers": ["Retry-After", "Link"]},
    })
    assert await boundary.dispatch({"operation": "check", "path": {}, "query": {}}) == {
        "status": status, "headers": {"Retry-After": "60"}, "body": {"kind": "no_content"},
    }


@pytest.mark.asyncio
async def test_json_response_exposes_only_selected_final_headers(
    transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.response = (
        b'HTTP/1.1 201 Created\r\nETag: W/"abc"\r\nLocation: /records/1\r\nSet-Cookie: private\r\n'
        b'Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\nLink: <ignored>\r\n\r\n'
    )
    request = HttpRequest("api", "GET", (), (), "json", response_headers=("ETag", "Link"))
    assert await transport.send(request) == RawHttpResponse(201, b"{}", headers=(("ETag", 'W/"abc"'),))


@pytest.mark.parametrize("header", [
    b"Location: /host-only-token", b"Location: /host%2Donly-token", b"Location: /first\r\nLOCATION: /second",
    b"Location: /host%252Donly-token", b"Location: /%25252525252F",
    b"Location: /\xff", b"Location: /" + b"a" * 4096,
])
@pytest.mark.asyncio
async def test_selected_headers_fail_closed_without_exposing_response_data(
    header: bytes, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.response = b"HTTP/1.1 200 OK\r\n" + header + b"\r\n\r\n"
    boundary = HttpRequestBoundary(targets={"api": "service"}, transport=transport, operations={
        "lookup": {"method": "GET", "target": "api", "path": ["items"], "response_headers": ["Location"]},
    })
    assert await boundary.dispatch({"operation": "lookup", "path": {}, "query": {}}) == {"error": "transport_error"}


@pytest.mark.asyncio
async def test_declared_location_does_not_expose_redirects(transport: HttpTransport, network: ControlledNetwork) -> None:
    network.response = b"HTTP/1.1 302 Found\r\nLocation: https://other.example.test/private\r\n\r\n"
    boundary = HttpRequestBoundary(targets={"api": "service"}, transport=transport, operations={
        "create": {"method": "POST", "target": "api", "path": ["items"], "response_headers": ["Location"]},
    })
    assert await boundary.dispatch({"operation": "create", "path": {}, "query": {}}) == {"error": "redirect_disallowed"}
    assert len(network.attempts) == 1


@pytest.mark.asyncio
async def test_redirect_is_not_followed_and_only_status_reaches_sdk_boundary(
    transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.response = (
        b"HTTP/1.1 307 Temporary Redirect\r\nLocation: https://other.example.test/sensitive\r\n"
        b"Content-Length: 12\r\n\r\nprivate body"
    )
    boundary = HttpRequestBoundary(targets={"api": "service"}, transport=transport)

    assert await boundary.dispatch({
        "target": "api", "method": "GET", "path": [], "query": [], "response_mode": "status",
    }) == {"error": "redirect_disallowed"}
    assert len(network.lookups) == len(network.attempts) == 1
    assert network.writers[0].aborted


@pytest.mark.parametrize("mode", ["json", "binary"])
@pytest.mark.parametrize("status", [b"204 No Content", b"205 Reset Content", b"404 Not Found", b"500 Internal Server Error"])
@pytest.mark.asyncio
async def test_no_content_and_error_statuses_do_not_expose_upstream_body(
    status: bytes, mode: str, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.response = b"HTTP/1.1 " + status + b"\r\nContent-Length: 12\r\n\r\nprivate body"
    response = await transport.send(HttpRequest("api", "GET", (), (), mode))

    assert response == RawHttpResponse(int(status[:3]), b"")
    assert network.writers[0].aborted


@pytest.mark.parametrize("method, statuses", [
    ("GET", (399,)), ("GET", (600,)), ("GET", (400, 400)), ("GET", tuple(range(400, 417))), ("HEAD", (404,)),
])
@pytest.mark.asyncio
async def test_invalid_error_statuses_are_denied_before_dns(
    method: str, statuses: tuple[int, ...], transport: HttpTransport, network: ControlledNetwork,
) -> None:
    with pytest.raises(HttpPolicyDenied):
        await transport.send(HttpRequest("api", method, (), (), "status", error_statuses=statuses))
    assert not network.lookups


@pytest.mark.parametrize("status", [200, 409, 422, 429, 503])
@pytest.mark.asyncio
async def test_only_declared_error_statuses_expose_validated_json_for_status_only_writes(
    status: int, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    body = b'{"reason":{"code":"busy","details":"private"},"trace":"hidden"}'
    network.response = b"HTTP/1.1 %d Response\r\nRetry-After: 30\r\nContent-Length: %d\r\n\r\n%s" % (status, len(body), body)
    schema = {
        "type": "object", "additionalProperties": False, "required": ["reason"],
        "properties": {"reason": {
            "type": "object", "additionalProperties": False, "required": ["code"], "properties": {"code": {"type": "string"}},
        }},
    }
    boundary = HttpRequestBoundary(targets={"api": "service"}, transport=transport, operations={
        "update": {
            "method": "POST", "target": "api", "path": ["items"], "response_headers": ["Retry-After"],
            "error_schemas": {"429": schema, "503": schema},
        },
    })
    result = await boundary.dispatch({"operation": "update", "path": {}, "query": {}})
    expected = {"kind": "json", "value": {"reason": {"code": "busy"}}} if status in (429, 503) else {"kind": "no_content"}
    assert result == {"status": status, "headers": {"Retry-After": "30"}, "body": expected}
    assert len(network.attempts) == 1


@pytest.mark.parametrize("echo", [b"host%2Donly-token", b"host%252Donly-token", b"oauth%2Dclient", b"oauth-secret"])
@pytest.mark.asyncio
async def test_error_message_cannot_return_encoded_credentials(
    echo: bytes, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    body = b'{"message":"Invalid token: ' + echo + b'"}'
    network.response = b"HTTP/1.1 401 Unauthorized\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
    boundary = HttpRequestBoundary(targets={"api": "service"}, transport=transport, operations={
        "read": {"method": "GET", "target": "api", "path": ["items"], "error_schemas": {"401": {
            "type": "object", "additionalProperties": False, "properties": {"message": {"type": "string"}},
        }}},
    })
    assert await boundary.dispatch({"operation": "read", "path": {}, "query": {}}) == {"error": "transport_error"}


@pytest.mark.asyncio
async def test_binary_download_projects_declared_errors_as_json(transport: HttpTransport, network: ControlledNetwork) -> None:
    body = b'{"reason":"missing","debug":"private"}'
    network.response = (
        b"HTTP/1.1 422 Error\r\nContent-Type: application/json\r\nRetry-After: 30\r\n"
        b"Content-Length: %d\r\n\r\n%s" % (len(body), body)
    )
    boundary = HttpRequestBoundary(targets={"api": "Documents"}, transport=transport, operations={
        "read": {
            "method": "GET", "target": "api", "path": ["documents"], "response_media_type": "application/pdf",
            "response_headers": ["Retry-After"],
            "error_schemas": {"422": {
                "type": "object", "additionalProperties": False, "properties": {"reason": {"type": "string"}},
            }},
        },
    })
    assert await boundary.dispatch({"operation": "read", "path": {}, "query": {}}) == {
        "status": 422, "headers": {"Retry-After": "30"}, "body": {"kind": "json", "value": {"reason": "missing"}},
    }


@pytest.mark.parametrize("content_type", [
    b"", b"Content-Type: text/plain\r\n", b"Content-Type: application/pdf\r\nContent-Type: application/pdf\r\n",
    b"Content-Type: application/pdf; bad=\xff\r\n",
])
@pytest.mark.asyncio
async def test_binary_success_requires_a_single_matching_final_content_type(
    content_type: bytes, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.response = b"HTTP/1.1 200 OK\r\n" + content_type + b"Content-Length: 7\r\n\r\nprivate"
    boundary = HttpRequestBoundary(targets={"api": "Documents"}, transport=transport, operations={
        "read": {"method": "GET", "target": "api", "path": ["documents"], "response_media_type": "application/pdf"},
    })
    assert await boundary.dispatch({"operation": "read", "path": {}, "query": {}}) == {
        "error": "response_contract_mismatch",
    }


@pytest.mark.parametrize("echo", [
    b"\xffhost-only-token\x00", b"\xffhost%252Donly-token", b"\x00oauth%2Dclient\xff",
    b64encode(b"oauth-secret"), b64encode(b"oauth-client"), b64encode(b"host-only-token"),
    b"%5Cu0068ost-only-token", b"\\u002568ost-only-token",
    b'{"value":"\\u0068ost%2Donly-token"}', b'{"\\u006fauth-secret":1}',
    b'{"value":"\\u0068ost-only-token","value":""}',
])
@pytest.mark.asyncio
async def test_binary_download_checks_for_credential_reflection_across_chunks(
    echo: bytes, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.response = (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"5\r\n%s\r\n%x\r\n%s\r\n0\r\n\r\n" % (echo[:5], len(echo) - 5, echo[5:])
    )
    with pytest.raises(RuntimeError, match=r"^Portable HTTPS request failed$") as failure:
        await transport.send(HttpRequest("api", "GET", (), (), "binary"))
    assert failure.value.__context__ is None
    assert network.writers[0].aborted


@pytest.mark.asyncio
async def test_binary_download_blocks_encoded_credentials_in_selected_headers(
    transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.response = (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\nContent-Length: 0\r\n"
        b'ETag: "%s"\r\n\r\n' % b64encode(b"oauth-secret")
    )
    with pytest.raises(RuntimeError, match=r"^Portable HTTPS request failed$"):
        await transport.send(HttpRequest("api", "GET", (), (), "binary", response_headers=("ETag",)))


@pytest.mark.parametrize("response,error", [
    (b"HTTP/1.1 307 Temporary Redirect\r\nLocation: https://other.example.test\r\n\r\n", "redirect_disallowed"),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 16\r\n\r\nprivate", "outcome_unknown"),
    (b"", "outcome_unknown"),
])
@pytest.mark.asyncio
async def test_binary_write_never_replays_or_discloses_payloads_on_failure(
    response: bytes, error: str, transport: HttpTransport, network: ControlledNetwork, caplog: pytest.LogCaptureFixture,
) -> None:
    network.response = response
    boundary = HttpRequestBoundary(targets={"api": "Documents"}, transport=transport, operations={
        "upload": {
            "method": "PATCH", "target": "api", "path": ["documents"], "request_encoding": "binary",
            "request_media_type": "application/pdf", "response_media_type": "application/pdf",
        },
    })
    encoded = b64encode(b"private-upload").decode("ascii")
    assert await boundary.dispatch({
        "operation": "upload", "path": {}, "query": {}, "binary_body": encoded,
    }) == {"error": error}
    assert len(network.attempts) == 1
    [writer] = network.writers
    [wire] = writer.writes
    assert wire.endswith(b"private-upload") and writer.aborted
    assert all(value not in caplog.text for value in ("private", encoded, _CREDENTIAL))


@pytest.mark.parametrize("mode,status", [("json", 200), ("json", 422), ("binary", 200)])
@pytest.mark.parametrize("response", [
    b"Content-Encoding: gzip\r\nContent-Length: 2\r\n\r\n{}",
    b"Content-Encoding: identity\r\nContent-Encoding: gzip\r\nContent-Length: 2\r\n\r\n{}",
    b"Content-Length: 1048577\r\n\r\n",
    b"Transfer-Encoding: chunked\r\n\r\n100001\r\n" + b"x" * 1048577 + b"\r\n0\r\n\r\n",
    b"Transfer-Encoding: chunked\r\n\r\n" + b"1\r\nx\r\n" * 200000 + b"0\r\n\r\n",
    b"Content-Length: 10\r\n\r\n{}",
    b"Content-Length: 17\r\n\r\n\"host-only-token\"",
    b"Content-Length: 22\r\n\r\n\"\\u0068ost-only-token\"",
], ids=["compressed", "duplicate-encoding", "declared-oversize", "chunked-oversize", "wire-oversize", "truncated", "echo", "escaped-echo"])
@pytest.mark.asyncio
async def test_unsafe_responses_are_rejected_without_exposing_upstream_data(
    response: bytes, mode: str, status: int, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.response = b"HTTP/1.1 %d Response\r\n" % status + response

    with pytest.raises(RuntimeError, match=r"^Portable HTTPS request failed$") as failure:
        await transport.send(HttpRequest("api", "GET", (), (), mode, error_statuses=(422,)))

    assert failure.value.__context__ is None
    assert network.writers[0].aborted


@pytest.mark.asyncio
async def test_chunked_identity_response_at_body_limit_is_received(
    transport: HttpTransport, network: ControlledNetwork,
) -> None:
    body = b'"' + b"x" * (1048576 - 2) + b'"'
    network.response = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n100000\r\n" + body + b"\r\n0\r\n\r\n"
    assert await transport.send(HttpRequest("api", "GET", (), (), "json")) == RawHttpResponse(200, body)


@pytest.mark.parametrize("request_value", [
    HttpRequest("api", "GET", (), (), "json"),
    HttpJsonRequest("api", "POST", (), (), "json", b"{}"),
], ids=["get", "post"])
@pytest.mark.asyncio
async def test_connection_failure_is_sanitized_and_never_retried(
    request_value: HttpRequest, transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.answers = (_PUBLIC_IPV4, _PUBLIC_IPV6)
    network.fail_connection = True
    with pytest.raises(RuntimeError, match=r"^Portable HTTPS request failed$") as failure:
        await transport.send(request_value)

    assert failure.value.__context__ is None
    assert len(network.attempts) == 1


@pytest.mark.asyncio
async def test_post_is_not_retried_after_request_was_written(
    transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.answers = (_PUBLIC_IPV4, _PUBLIC_IPV6)
    network.response = b""

    with pytest.raises(RuntimeError, match=r"^Portable HTTPS request failed$"):
        await transport.send(HttpJsonRequest("api", "POST", (), (), "status", b"{}"))

    assert len(network.attempts) == 1
    [writer] = network.writers
    assert writer.writes and writer.aborted


@pytest.mark.parametrize("phase", ["dns", "response"])
@pytest.mark.asyncio
async def test_deadline_covers_dns_and_response_reading(
    phase: str, transport: HttpTransport, network: ControlledNetwork, monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeout_at = asyncio.timeout_at

    def shortened_timeout(deadline: float | None) -> asyncio.Timeout:
        assert deadline is not None
        return timeout_at(min(deadline, asyncio.get_running_loop().time() + 0.2))

    monkeypatch.setattr(asyncio, "timeout_at", shortened_timeout)
    network.stall_lookup = phase == "dns"
    network.stall_response = phase == "response"

    with pytest.raises(TimeoutError, match=r"^Portable HTTPS request timed out$"):
        await transport.send(HttpRequest("api", "GET", (), (), "json"))

    if phase == "dns":
        assert network.lookups
        assert not network.attempts
    else:
        assert network.request_sent.is_set()
        [writer] = network.writers
        assert writer.aborted


@pytest.mark.asyncio
async def test_caller_cancellation_propagates_and_aborts_connection(
    transport: HttpTransport, network: ControlledNetwork,
) -> None:
    network.stall_response = True
    request = asyncio.create_task(transport.send(HttpRequest("api", "GET", (), (), "json")))
    await network.request_sent.wait()
    request.cancel()

    with pytest.raises(asyncio.CancelledError):
        await request

    assert network.writers[0].aborted
