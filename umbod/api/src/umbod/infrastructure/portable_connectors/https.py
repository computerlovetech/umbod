import asyncio
import json
import re
import socket
import ssl
from base64 import b64encode, urlsafe_b64encode
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum, auto
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from unicodedata import category
from urllib.parse import quote, unquote_to_bytes, urlencode

import h11
from umbod_sdk.connectors.api.http import (
    HttpBinaryRequest, HttpFormRequest, HttpJsonRequest, HttpMultipartRequest,
    HttpPolicyDenied, HttpRequest, HttpTransport, RawHttpResponse,
)
from umbod_sdk.connectors.api.http_binary import MAX_BODY_BYTES as _MAX_BODY_BYTES, validate_media_type
from umbod_sdk.connectors.api.http_headers import (
    MAX_HEADERS, project_response_headers, validate_header_name, validate_header_value, validate_response_headers,
    validate_token_header_name, validate_token_slot,
)
from umbod_sdk.connectors.api.http_operations import BODY_METHODS, MAX_ERROR_SCHEMAS, OPERATION_METHODS

from umbod.core.connectors.http_authorization import (
    TrustedAuthorization,
    TrustedBearerAuthorization,
    TrustedHeaderAuthorization,
    apply_trusted_authorization,
    is_bearer_token68,
)
from umbod.core.network import resolve_public_addresses


__all__ = ["BoundPortableHttpsTransport", "PortableHttpsDestination", "create_bound_portable_https_transport"]

_DEADLINE_SECONDS = 3.0
_MAX_WIRE_BYTES = _MAX_BODY_BYTES + 64 * 1024
_READ_BYTES = 16 * 1024
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NUMERIC_DNS_LABEL = re.compile(r"(?:[0-9]+|0x[0-9a-f]*)")
_GLOBAL_IPV6_UNICAST = ip_network("2000::/3")
_PATH_DELIMITERS = frozenset("/\\%:?#")


@dataclass(frozen=True, slots=True)
class PortableHttpsDestination:
    host: str
    authorize: Callable[[], Awaitable[TrustedAuthorization]] = field(repr=False)

    def __post_init__(self) -> None:
        labels = self.host.split(".")
        if (
            len(self.host) > 253
            or len(labels) < 2
            or _NUMERIC_DNS_LABEL.fullmatch(labels[-1])
            or not all(_DNS_LABEL.fullmatch(label) for label in labels)
        ):
            raise ValueError("Invalid portable HTTPS host")


@dataclass(frozen=True, slots=True)
class _ValidatedRequestTarget:
    value: str = field(repr=False)


class _RequestTargetDenied(Enum):
    INVALID = auto()


def portable_tls_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    context.set_alpn_protocols(["http/1.1"])
    return context


@asynccontextmanager
async def public_https_connection(
    host: str, tls: ssl.SSLContext,
) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _DEADLINE_SECONDS
    async with asyncio.timeout_at(deadline):
        address = await _resolve_address(host)
        reader, writer = await asyncio.open_connection(
            str(address), 443, ssl=tls, server_hostname=host,
            family=socket.AF_INET if address.version == 4 else socket.AF_INET6,
            flags=socket.AI_NUMERICHOST,
        )
        try:
            yield reader, writer
            if loop.time() >= deadline:
                raise TimeoutError
        finally:
            writer.transport.abort()


class BoundPortableHttpsTransport(HttpTransport):
    def __init__(self, destinations: Mapping[str, PortableHttpsDestination]) -> None:
        self._destinations = dict(destinations)
        self._tls = portable_tls_context()

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        body = _request_body(request)
        _validate_headers(request)
        if type(request.target) is not str or request.target not in self._destinations:
            raise HttpPolicyDenied("Portable HTTPS request denied")
        destination = self._destinations[request.target]
        target = _validate_request_target(request)
        if target is _RequestTargetDenied.INVALID:
            raise HttpPolicyDenied("Portable HTTPS request denied")
        try:
            async with public_https_connection(destination.host, self._tls) as (reader, writer):
                authorization = await destination.authorize()
                credentials = _credentials(authorization, request.token_headers)
                headers = _request_headers(destination.host, authorization, request, body)
                message = h11.Request(method=request.method, target=target.value, headers=headers.items())
                protocol = await send_request(writer, message, body)
                return await _read_response(reader, protocol, request, credentials)
        except TimeoutError:
            failure = TimeoutError("Portable HTTPS request timed out")
        except HttpPolicyDenied:
            failure = HttpPolicyDenied("Portable HTTPS request denied")
        except Exception:
            failure = RuntimeError("Portable HTTPS request failed")
        raise failure


def create_bound_portable_https_transport(
    target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]],
) -> HttpTransport:
    return BoundPortableHttpsTransport({target: PortableHttpsDestination(host, authorize)})


async def _resolve_address(host: str) -> IPv4Address | IPv6Address:
    try:
        addresses = [ip_address(literal) for literal in await resolve_public_addresses(host + ".", 443)]
        if any(isinstance(address, IPv6Address) and address not in _GLOBAL_IPV6_UNICAST for address in addresses):
            raise ValueError
        return addresses[0]
    except ValueError:
        raise HttpPolicyDenied("Portable HTTPS destination denied") from None


def _request_body(request: HttpRequest) -> bytes:
    if type(request.method) is not str or request.method not in OPERATION_METHODS:
        raise HttpPolicyDenied("Portable HTTPS request denied")
    if type(request) is HttpRequest:
        return b""
    if type(request) not in (HttpJsonRequest, HttpFormRequest, HttpBinaryRequest, HttpMultipartRequest):
        raise HttpPolicyDenied("Portable HTTPS request denied")
    if request.method not in BODY_METHODS:
        raise HttpPolicyDenied("Portable HTTPS request denied")
    if type(request.body) is not bytes or len(request.body) > _MAX_BODY_BYTES:
        raise HttpPolicyDenied("Portable HTTPS request denied")
    if not request.body and type(request) is HttpJsonRequest:
        raise HttpPolicyDenied("Portable HTTPS request denied")
    if type(request) is HttpBinaryRequest and not _valid_media_type(request.media_type):
        raise HttpPolicyDenied("Portable HTTPS request denied")
    if type(request) is HttpMultipartRequest and not _valid_multipart(request):
        raise HttpPolicyDenied("Portable HTTPS request denied")
    return request.body


def _valid_media_type(value: object) -> bool:
    try:
        validate_media_type(value)
    except ValueError:
        return False
    return True


def _valid_multipart(request: HttpMultipartRequest) -> bool:
    if type(request.boundary) is not str or not re.fullmatch("[a-f0-9]{48}", request.boundary):
        return False
    delimiter = b"--" + request.boundary.encode("ascii")
    return (
        request.body.startswith(delimiter + b"\r\n")
        and request.body.endswith(b"\r\n" + delimiter + b"--\r\n")
        and request.body.count(delimiter) <= 65
    )


def _validate_headers(request: HttpRequest) -> None:
    try:
        validate_response_headers(request.response_headers)
        if type(request.headers) is not tuple or type(request.token_headers) is not tuple:
            raise ValueError
        if len(request.headers) + len(request.token_headers) > MAX_HEADERS:
            raise ValueError
        names: set[str] = set()
        slots: set[str] = set()
        for pair in request.token_headers:
            if type(pair) is not tuple or len(pair) != 2:
                raise ValueError
            slot, header = pair
            validate_token_slot(slot)
            validate_token_header_name(header)
            if slot in slots or header.lower() in names:
                raise ValueError
            slots.add(slot)
            names.add(header.lower())
        for pair in request.headers:
            if type(pair) is not tuple or len(pair) != 2:
                raise ValueError
            name, value = pair
            validate_header_name(name)
            validate_header_value(value)
            if name.lower() in names:
                raise ValueError
            names.add(name.lower())
    except ValueError:
        raise HttpPolicyDenied("Portable HTTPS headers denied") from None


def _credentials(
    authorization: TrustedAuthorization, token_headers: tuple[tuple[str, str], ...],
) -> tuple[str, ...]:
    if isinstance(authorization, TrustedHeaderAuthorization):
        if not token_headers or authorization.tokens.keys() != {name for _, name in token_headers}:
            raise HttpPolicyDenied("Portable HTTPS credential unavailable")
        values = tuple(token.get_secret_value() for token in authorization.tokens.values())
        if not all(re.fullmatch(r"[!-~]{1,4096}", value) for value in values):
            raise HttpPolicyDenied("Portable HTTPS credential unavailable")
        return values
    if token_headers:
        raise HttpPolicyDenied("Portable HTTPS credential unavailable")
    if isinstance(authorization, TrustedBearerAuthorization):
        value = authorization.token.get_secret_value()
        if not is_bearer_token68(value):
            raise HttpPolicyDenied("Portable HTTPS credential unavailable")
        return (value, *(secret.get_secret_value() for secret in authorization.protected_values))
    return ()


def _request_headers(
    host: str, authorization: TrustedAuthorization, request: HttpRequest, body: bytes,
) -> dict[str, str]:
    headers = apply_trusted_authorization({"Host": host, **dict(request.headers)}, authorization)
    headers.update({"Accept-Encoding": "identity", "Connection": "close"})
    if type(request) is HttpFormRequest:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif type(request) is HttpJsonRequest:
        headers["Content-Type"] = "application/json"
    elif type(request) is HttpBinaryRequest:
        headers["Content-Type"] = request.media_type
    elif type(request) is HttpMultipartRequest:
        headers["Content-Type"] = f"multipart/form-data; boundary={request.boundary}"
    if request.method in BODY_METHODS:
        headers["Content-Length"] = str(len(body))
    return headers


async def send_request(writer: asyncio.StreamWriter, message: h11.Request, body: bytes) -> h11.Connection:
    protocol = h11.Connection(h11.CLIENT)
    start = protocol.send(message) or b""
    data = (protocol.send(h11.Data(data=body)) or b"") if body else b""
    writer.write(start + data + (protocol.send(h11.EndOfMessage()) or b""))
    await writer.drain()
    return protocol


def _valid_response_contract(request: HttpRequest) -> bool:
    if type(request.response_mode) is not str or request.response_mode not in ("json", "status", "binary"):
        return False
    statuses = request.error_statuses
    if type(statuses) is not tuple or len(statuses) > MAX_ERROR_SCHEMAS:
        return False
    if request.method == "HEAD":
        return request.response_mode == "status" and not statuses
    return all(type(code) is int and 400 <= code <= 599 for code in statuses) and tuple(sorted(set(statuses))) == statuses


def _validate_request_target(request: HttpRequest) -> _ValidatedRequestTarget | _RequestTargetDenied:
    if not _valid_response_contract(request):
        return _RequestTargetDenied.INVALID
    if not isinstance(request.path, (tuple, list)) or not all(_is_path_segment(segment) for segment in request.path):
        return _RequestTargetDenied.INVALID
    if not isinstance(request.query, (tuple, list)) or len(request.query) > 32:
        return _RequestTargetDenied.INVALID
    if not all(_is_query_pair(pair) for pair in request.query):
        return _RequestTargetDenied.INVALID
    try:
        if len("/".join(request.path).encode("utf-8")) > 2048:
            return _RequestTargetDenied.INVALID
        query = urlencode(request.query)
        if len(query) > 4096:
            return _RequestTargetDenied.INVALID
        path = "/" + "/".join(quote(segment, safe="") for segment in request.path)
    except UnicodeEncodeError:
        return _RequestTargetDenied.INVALID
    return _ValidatedRequestTarget(f"{path}?{query}" if query else path)


def _is_query_pair(pair: object) -> bool:
    return (
        isinstance(pair, tuple) and len(pair) == 2
        and isinstance(pair[0], str) and bool(pair[0]) and isinstance(pair[1], str)
    )


def _is_path_segment(segment: str) -> bool:
    return isinstance(segment, str) and bool(segment) and segment not in (".", "..") and not any(
        character in _PATH_DELIMITERS or character.isspace() or category(character) in ("Cc", "Cf")
        for character in segment
    )


def _check_credential_echo(encoded: bytes, credentials: tuple[bytes, ...]) -> None:
    for _ in range(5):
        if any(secret in encoded for secret in credentials):
            raise ValueError
        decoded = unquote_to_bytes(encoded) if b"%" in encoded else encoded
        if b"\\" in decoded:
            if decoded != encoded and any(secret in decoded for secret in credentials):
                raise ValueError
            decoded = re.sub(rb'\\(?:u00[0-7][a-fA-F0-9]|["\\/])', _decode_ascii_escape, decoded)
        if decoded == encoded:
            return
        encoded = decoded
    raise ValueError


def _selected_headers(
    names: tuple[str, ...], headers: Iterable[tuple[bytes, bytes]], credentials: tuple[str, ...],
) -> tuple[tuple[str, str], ...]:
    if not names:
        return ()
    selected = {name.lower().encode("ascii") for name in names}
    fields = tuple((name.decode("ascii"), value.decode("ascii")) for name, value in headers if name in selected)
    projected = project_response_headers(names, fields)
    if credentials:
        secrets = _credential_variants(credentials)
        for value in projected.values():
            _check_credential_echo(value.encode("ascii"), secrets)
    return tuple(projected.items())


def _content_type(headers: Iterable[tuple[bytes, bytes]]) -> str:
    values = [value for name, value in headers if name == b"content-type"]
    return values[0].decode("latin-1") if len(values) == 1 else ""


def _expects_body(request: HttpRequest, status: int) -> bool:
    if status >= 400:
        return status in request.error_statuses
    return request.response_mode != "status" and status not in (204, 205)


async def response_events(
    reader: asyncio.StreamReader, protocol: h11.Connection, max_wire_bytes: int,
) -> AsyncIterator[h11.Response | h11.Data | h11.EndOfMessage]:
    received = 0
    while True:
        event = protocol.next_event()
        if event is h11.NEED_DATA:
            chunk = await reader.read(_READ_BYTES)
            received += len(chunk)
            if received > max_wire_bytes:
                raise ValueError
            protocol.receive_data(chunk)
        elif isinstance(event, (h11.Response, h11.Data, h11.EndOfMessage)):
            yield event
            if isinstance(event, h11.EndOfMessage):
                return
        elif not isinstance(event, h11.InformationalResponse) or event.status_code == 101:
            raise ValueError


async def _read_response(
    reader: asyncio.StreamReader, protocol: h11.Connection, request: HttpRequest, credentials: tuple[str, ...],
) -> RawHttpResponse:
    status = 0
    content_type = ""
    headers: tuple[tuple[str, str], ...] = ()
    body = bytearray()
    async for event in response_events(reader, protocol, _MAX_WIRE_BYTES):
        if isinstance(event, h11.Response):
            status = event.status_code
            if not 200 <= status <= 599:
                raise ValueError
            if 300 <= status < 400:
                return RawHttpResponse(status, b"")
            headers = _selected_headers(request.response_headers, event.headers, credentials)
            if not _expects_body(request, status):
                return RawHttpResponse(status, b"", headers=headers)
            _check_response_headers(event.headers)
            if request.response_mode == "binary" and status < 300:
                content_type = _content_type(event.headers)
        elif isinstance(event, h11.Data):
            if len(body) + len(event.data) > _MAX_BODY_BYTES:
                raise ValueError
            body.extend(event.data)
    if request.response_mode == "binary" and status < 300:
        payload = _checked_binary(bytes(body), credentials)
        return RawHttpResponse(status, payload, headers=headers, content_type=content_type)
    return RawHttpResponse(status, _checked_body(bytes(body), credentials), headers=headers)


def _check_response_headers(headers: Iterable[tuple[bytes, bytes]]) -> None:
    for name, value in headers:
        if name == b"content-encoding" and value.lower() != b"identity":
            raise ValueError
        if name == b"content-length" and int(value) > _MAX_BODY_BYTES:
            raise ValueError


def _checked_binary(body: bytes, credentials: tuple[str, ...]) -> bytes:
    if not credentials:
        return body
    _check_credential_echo(body, _credential_variants(credentials))
    return body


def _credential_variants(credentials: tuple[str, ...]) -> tuple[bytes, ...]:
    variants: set[bytes] = set()
    for credential in credentials:
        secret = credential.encode("utf-8")
        variants.update((secret, b64encode(secret).rstrip(b"="), urlsafe_b64encode(secret).rstrip(b"=")))
    return tuple(variants)


def _decode_ascii_escape(match: re.Match[bytes]) -> bytes:
    value = match[0]
    return value[1:] if len(value) == 2 else bytes.fromhex(value[-2:].decode("ascii"))


def _checked_body(body: bytes, credentials: tuple[str, ...]) -> bytes:
    if not credentials:
        return body
    try:
        pending: list[object] = [json.loads(body.decode("utf-8"), parse_int=str, parse_float=str)]
    except (ValueError, RecursionError):
        if any(value.encode("ascii") in body for value in credentials):
            raise ValueError from None
        return body
    secrets = tuple(secret.encode("ascii") for secret in credentials)
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str):
            _check_credential_echo(item.encode("utf-8"), secrets)
        elif json.dumps(item) in credentials:
            raise ValueError
    return body
