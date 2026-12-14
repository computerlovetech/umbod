import asyncio
import json
import re
import socket
import ssl
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from unicodedata import category
from urllib.parse import quote, urlencode

import h11
from umbod_sdk.connectors.api.http import HttpJsonRequest, HttpPolicyDenied, HttpRequest, HttpTransport, RawHttpResponse

from umbod_sdk.connectors.api.http_headers import (
    MAX_HEADERS, validate_header_name, validate_header_value, validate_token_header_name,
)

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
_MAX_BODY_BYTES = 1024 * 1024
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


class BoundPortableHttpsTransport(HttpTransport):
    def __init__(self, destinations: Mapping[str, PortableHttpsDestination]) -> None:
        self._destinations = dict(destinations)
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._tls.load_default_certs()
        self._tls.set_alpn_protocols(["http/1.1"])

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        body = _request_body(request)
        _validate_headers(request)
        if type(request.target) is not str or request.target not in self._destinations:
            raise HttpPolicyDenied("Portable HTTPS request denied")
        destination = self._destinations[request.target]
        target = _validate_request_target(request)
        if target is _RequestTargetDenied.INVALID:
            raise HttpPolicyDenied("Portable HTTPS request denied")
        deadline = asyncio.get_running_loop().time() + _DEADLINE_SECONDS
        try:
            async with asyncio.timeout_at(deadline):
                address = await _resolve_address(destination.host)
                response = await self._exchange(destination, address, target, request, body)
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
                return response
        except TimeoutError:
            failure = TimeoutError("Portable HTTPS request timed out")
        except HttpPolicyDenied:
            failure = HttpPolicyDenied("Portable HTTPS request denied")
        except Exception:
            failure = RuntimeError("Portable HTTPS request failed")
        raise failure

    async def _exchange(
        self, destination: PortableHttpsDestination, address: IPv4Address | IPv6Address,
        target: _ValidatedRequestTarget, request: HttpRequest, body: bytes,
    ) -> RawHttpResponse:
        reader, writer = await asyncio.open_connection(
            str(address), 443, ssl=self._tls, server_hostname=destination.host,
            family=socket.AF_INET if address.version == 4 else socket.AF_INET6,
            flags=socket.AI_NUMERICHOST,
        )
        try:
            authorization = await destination.authorize()
            credential = _credential(authorization, request.token_header)
            protocol = h11.Connection(h11.CLIENT)
            headers = _request_headers(destination.host, authorization, request.headers, body)
            message = h11.Request(method=request.method, target=target.value, headers=headers.items())
            writer.write(_encode_request(protocol, message, body))
            await writer.drain()
            return await _read_response(reader, protocol, request.response_mode, credential)
        finally:
            writer.transport.abort()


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
    if type(request) is HttpRequest and type(request.method) is str and request.method in ("GET", "DELETE", "HEAD"):
        return b""
    if type(request) is HttpJsonRequest and type(request.method) is str and request.method in ("POST", "PUT", "PATCH"):
        if type(request.body) is bytes and 0 < len(request.body) <= _MAX_BODY_BYTES:
            return request.body
    raise HttpPolicyDenied("Portable HTTPS request denied")


def _validate_headers(request: HttpRequest) -> None:
    try:
        if type(request.headers) is not tuple or len(request.headers) + bool(request.token_header) > MAX_HEADERS:
            raise ValueError
        names: set[str] = set()
        if request.token_header != "":
            validate_token_header_name(request.token_header)
            names.add(request.token_header.lower())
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


def _credential(authorization: TrustedAuthorization, token_header: str) -> str:
    if isinstance(authorization, TrustedHeaderAuthorization):
        value = authorization.token.get_secret_value()
        if authorization.header_name != token_header or not token_header or not re.fullmatch(r"[!-~]{1,4096}", value):
            raise HttpPolicyDenied("Portable HTTPS credential unavailable")
        return value
    if token_header:
        raise HttpPolicyDenied("Portable HTTPS credential unavailable")
    if isinstance(authorization, TrustedBearerAuthorization):
        value = authorization.token.get_secret_value()
        if not is_bearer_token68(value):
            raise HttpPolicyDenied("Portable HTTPS credential unavailable")
        return value
    return ""


def _request_headers(
    host: str, authorization: TrustedAuthorization, custom: tuple[tuple[str, str], ...], body: bytes,
) -> dict[str, str]:
    headers = apply_trusted_authorization({"Host": host, **dict(custom)}, authorization)
    headers.update({"Accept-Encoding": "identity", "Connection": "close"})
    if body:
        headers.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
    return headers


def _encode_request(protocol: h11.Connection, message: h11.Request, body: bytes) -> bytes:
    start = protocol.send(message) or b""
    data = (protocol.send(h11.Data(data=body)) or b"") if body else b""
    return start + data + (protocol.send(h11.EndOfMessage()) or b"")


def _validate_request_target(request: HttpRequest) -> _ValidatedRequestTarget | _RequestTargetDenied:
    if type(request.response_mode) is not str or request.response_mode not in ("json", "status"):
        return _RequestTargetDenied.INVALID
    if request.method == "HEAD" and request.response_mode != "status":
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


async def _read_response(
    reader: asyncio.StreamReader, protocol: h11.Connection, response_mode: str, credential: str,
) -> RawHttpResponse:
    received = 0
    status = 0
    body = bytearray()
    while True:
        event = protocol.next_event()
        if event is h11.NEED_DATA:
            chunk = await reader.read(_READ_BYTES)
            received += len(chunk)
            if received > _MAX_WIRE_BYTES:
                raise ValueError
            protocol.receive_data(chunk)
        elif isinstance(event, h11.Response):
            status = event.status_code
            if not 200 <= status <= 599:
                raise ValueError
            if response_mode == "status" or status in (204, 205) or status >= 300:
                return RawHttpResponse(status, b"")
            _check_response_headers(event.headers)
        elif isinstance(event, h11.Data):
            if len(body) + len(event.data) > _MAX_BODY_BYTES:
                raise ValueError
            body.extend(event.data)
        elif isinstance(event, h11.EndOfMessage):
            return RawHttpResponse(status, _checked_body(bytes(body), credential))
        elif not isinstance(event, h11.InformationalResponse) or event.status_code == 101:
            raise ValueError


def _check_response_headers(headers: Iterable[tuple[bytes, bytes]]) -> None:
    for name, value in headers:
        if name == b"content-encoding" and value.lower() != b"identity":
            raise ValueError
        if name == b"content-length" and int(value) > _MAX_BODY_BYTES:
            raise ValueError


def _checked_body(body: bytes, credential: str) -> bytes:
    if not credential:
        return body
    try:
        pending: list[object] = [json.loads(body.decode("utf-8"), parse_int=str, parse_float=str)]
    except (ValueError, RecursionError):
        if credential.encode("ascii") in body:
            raise ValueError from None
        return body
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str):
            if credential in item:
                raise ValueError
        elif credential in ("true", "false", "null") and credential == json.dumps(item):
            raise ValueError
    return body
