import socket
import ssl
from collections.abc import Iterable
from typing import Optional

import anyio
import httpcore2
import pytest
from pydantic import SecretStr

from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.network import SafeOAuthHttpTransport
from umbod.core.network import McpAddressPolicy, PublicAddressNetworkBackend, public_http_connection_pool
from umbod.core.network.adapters import AddressCheckedNetworkBackend
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.transport import (
    OAuthDestination,
    OAuthHttpRequest,
    OAuthHttpTransport,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.authorization.models import PersonalOAuthProviderFailure


class MemoryStream(httpcore2.AsyncNetworkStream):
    def __init__(self, content: bytes) -> None:
        self.content = content
        self.written = bytearray()
        self.server_hostname: Optional[str] = None
        self.ssl_context: Optional[ssl.SSLContext] = None
        self.closed = False

    async def read(self, max_bytes: int, timeout: Optional[float]) -> bytes:
        content, self.content = self.content[:max_bytes], self.content[max_bytes:]
        return content

    async def write(self, buffer: bytes, timeout: Optional[float]) -> None:
        self.written.extend(buffer)

    async def aclose(self) -> None:
        self.closed = True

    async def start_tls(
        self, ssl_context: ssl.SSLContext, server_hostname: Optional[str], timeout: Optional[float],
    ) -> httpcore2.AsyncNetworkStream:
        self.server_hostname = server_hostname
        self.ssl_context = ssl_context
        return self

    def get_extra_info(self, info: str) -> object:
        return None


class MemoryNetwork(httpcore2.AsyncNetworkBackend):
    def __init__(self, stream: MemoryStream) -> None:
        self.stream = stream
        self.targets: list[tuple[str, int]] = []

    async def connect_tcp(
        self, host: str, port: int, timeout: Optional[float], local_address: Optional[str],
        socket_options: Optional[Iterable[tuple[int, int, object]]],
    ) -> httpcore2.AsyncNetworkStream:
        self.targets.append((host, port))
        return self.stream

    async def connect_unix_socket(
        self, path: str, timeout: Optional[float], socket_options: Optional[Iterable[tuple[int, int, object]]],
    ) -> httpcore2.AsyncNetworkStream:
        raise AssertionError("Unexpected Unix socket")

    async def sleep(self, seconds: float) -> None:
        raise AssertionError("Unexpected retry")


def request(url: str) -> OAuthHttpRequest:
    return OAuthHttpRequest(method="POST", url=url, content_type="application/json", body=SecretStr("{}"))


@pytest.mark.parametrize(("require_public_ip", "address"), [(True, "93.184.216.34"), (False, "100.84.162.113")])
@pytest.mark.asyncio
async def test_connect_time_resolution_pins_literal_address_and_preserves_tls_hostname(
    monkeypatch: pytest.MonkeyPatch, require_public_ip: bool, address: str,
) -> None:
    lookups: list[str] = []

    async def resolve(host: str, port: int, *, type: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(anyio, "getaddrinfo", resolve)
    policy = McpAddressPolicy(require_public_ip=require_public_ip)
    stream = MemoryStream(content=b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
    network = MemoryNetwork(stream=stream)
    async with httpcore2.AsyncConnectionPool(
        network_backend=AddressCheckedNetworkBackend(network, policy.validate), ssl_context=ssl.create_default_context(), retries=0,
    ) as pool:
        transport: OAuthHttpTransport = SafeOAuthHttpTransport(pool=pool, address_policy=policy)
        await transport.validate_destination(OAuthDestination(url="https://issuer.example/authorize"))
        result = await transport.request(request("https://issuer.example/token"))
    assert result.status == 200
    assert result.body == b"{}"
    assert lookups == ["issuer.example", "issuer.example"]
    assert network.targets == [(address, 443)]
    assert stream.server_hostname == "issuer.example"
    assert stream.ssl_context is not None
    assert stream.ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert stream.ssl_context.check_hostname
    assert b"Host: issuer.example" in stream.written


@pytest.mark.asyncio
@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.0.1", "169.254.169.254", "0.0.0.0",
    "192.0.2.1", "224.0.0.1", "240.0.0.1", "::1", "fc00::1", "fe80::1", "2001:db8::1",
    "::ffff:93.184.216.34", "::ffff:127.0.0.1", "ff02::1",
])
async def test_any_nonpublic_dns_answer_blocks_entire_connection(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    async def resolve(host: str, port: int, *, type: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, port)),
        ]

    monkeypatch.setattr(anyio, "getaddrinfo", resolve)
    network = MemoryNetwork(stream=MemoryStream(content=b""))
    backend: httpcore2.AsyncNetworkBackend = PublicAddressNetworkBackend(backend=network)
    with pytest.raises(ValueError, match="Nonpublic address"):
        await backend.connect_tcp(host="issuer.example", port=443, timeout=1.0, local_address=None, socket_options=None)
    assert not network.targets


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_address", ["127.0.0.1", "169.254.169.254", "100.100.100.200"])
async def test_private_mode_rejects_mixed_dns_before_oauth_validation_or_dial(
    monkeypatch: pytest.MonkeyPatch, blocked_address: str,
) -> None:
    async def resolve(host: str, port: int, *, type: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.84.162.113", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (blocked_address, port)),
        ]

    monkeypatch.setattr(anyio, "getaddrinfo", resolve)
    policy = McpAddressPolicy(require_public_ip=False)
    network = MemoryNetwork(stream=MemoryStream(content=b""))
    async with httpcore2.AsyncConnectionPool(
        network_backend=AddressCheckedNetworkBackend(network, policy.validate), ssl_context=ssl.create_default_context(), retries=0,
    ) as pool:
        transport = SafeOAuthHttpTransport(pool=pool, address_policy=policy)
        with pytest.raises(PersonalOAuthProviderFailure):
            await transport.validate_destination(OAuthDestination(url="https://issuer.example/authorize"))
        with pytest.raises(PersonalOAuthProviderFailure):
            await transport.request(request("https://issuer.example/token"))

    assert not network.targets


@pytest.mark.asyncio
async def test_each_new_connection_resolves_again_and_rebinding_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def resolve(host: str, port: int, *, type: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        nonlocal calls
        calls += 1
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34" if calls == 1 else "127.0.0.1", port))]

    monkeypatch.setattr(anyio, "getaddrinfo", resolve)
    network = MemoryNetwork(stream=MemoryStream(content=b""))
    backend: httpcore2.AsyncNetworkBackend = PublicAddressNetworkBackend(backend=network)
    await backend.connect_tcp(host="issuer.example", port=443, timeout=1.0, local_address=None, socket_options=None)
    with pytest.raises(ValueError, match=r"^Nonpublic address$"):
        await backend.connect_tcp(host="issuer.example", port=443, timeout=1.0, local_address=None, socket_options=None)
    assert network.targets == [("93.184.216.34", 443)]


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [
    b"HTTP/1.1 302 Found\r\nLocation: https://private.example\r\nContent-Length: 0\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nContent-Length: 1048577\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n100001\r\n" + b"x" * 1_048_577 + b"\r\n0\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 2\r\n\r\n{}",
    b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\nshort",
])
async def test_transport_rejects_redirects_oversized_and_invalid_responses_without_retries(content: bytes, public_dns: list[str]) -> None:
    stream = MemoryStream(content=content)
    network = MemoryNetwork(stream=stream)
    async with httpcore2.AsyncConnectionPool(network_backend=PublicAddressNetworkBackend(backend=network), retries=0) as pool:
        transport: OAuthHttpTransport = SafeOAuthHttpTransport(pool=pool, address_policy=McpAddressPolicy(require_public_ip=True))
        with pytest.raises(PersonalOAuthProviderFailure) as caught:
            await transport.request(request("https://issuer.example/token"))
    assert str(caught.value) == "Personal OAuth provider request failed"
    assert len(network.targets) == 1
    assert stream.closed


@pytest.mark.asyncio
async def test_transport_accepts_exact_body_budget(public_dns: list[str]) -> None:
    content = b"x" * 1_048_576
    stream = MemoryStream(content=b"HTTP/1.1 200 OK\r\nContent-Length: 1048576\r\n\r\n" + content)
    network = MemoryNetwork(stream=stream)
    async with httpcore2.AsyncConnectionPool(network_backend=PublicAddressNetworkBackend(backend=network)) as pool:
        transport: OAuthHttpTransport = SafeOAuthHttpTransport(pool=pool, address_policy=McpAddressPolicy(require_public_ip=True))
        result = await transport.request(request("https://issuer.example/token"))
    assert result.body == content


@pytest.mark.asyncio
async def test_authorization_destination_is_public_dns_validated_without_connecting(public_dns: list[str]) -> None:
    async with public_http_connection_pool(max_connections=10) as pool:
        transport: OAuthHttpTransport = SafeOAuthHttpTransport(pool=pool, address_policy=McpAddressPolicy(require_public_ip=True))
        await transport.validate_destination(OAuthDestination(url="https://issuer.example/authorize"))
    assert public_dns == ["issuer.example"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("error_type", "reason"), [(socket.gaierror, "network_failure"), (TimeoutError, "timeout")])
async def test_dns_failure_is_fixed_secret_free_provider_failure(
    monkeypatch: pytest.MonkeyPatch, error_type: type[OSError], reason: str,
) -> None:
    async def resolve(host: str, port: int, *, type: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        raise error_type("sensitive-provider-hostname")

    monkeypatch.setattr(anyio, "getaddrinfo", resolve)
    async with public_http_connection_pool(max_connections=10) as pool:
        transport: OAuthHttpTransport = SafeOAuthHttpTransport(pool=pool, address_policy=McpAddressPolicy(require_public_ip=True))
        with pytest.raises(PersonalOAuthProviderFailure) as caught:
            await transport.validate_destination(OAuthDestination(url="https://issuer.example/authorize"))
    assert str(caught.value) == "Personal OAuth provider request failed"
    assert caught.value.evidence.reason == reason


@pytest.mark.asyncio
async def test_private_literal_fails_without_dns_or_connection(public_dns: list[str]) -> None:
    async with public_http_connection_pool(max_connections=10) as pool:
        transport: OAuthHttpTransport = SafeOAuthHttpTransport(pool=pool, address_policy=McpAddressPolicy(require_public_ip=True))
        with pytest.raises(PersonalOAuthProviderFailure):
            await transport.request(request("https://127.0.0.1/mcp"))
    assert not public_dns


class FailingEvidenceStream(MemoryStream):
    def __init__(self, content: bytes, error: Exception, cleanup_error: bool) -> None:
        super().__init__(content)
        self.error = error
        self.cleanup_error = cleanup_error

    async def read(self, max_bytes: int, timeout: Optional[float]) -> bytes:
        if not self.content:
            raise self.error
        return await super().read(max_bytes, timeout)

    async def aclose(self) -> None:
        self.closed = True
        if self.cleanup_error:
            raise RuntimeError("cleanup-credential-sentinel")


@pytest.mark.asyncio
@pytest.mark.parametrize("error,reason", [
    (httpcore2.ReadTimeout("credential-sentinel"), "timeout"),
    (httpcore2.ReadError("credential-sentinel"), "network_failure"),
    (RuntimeError("credential-sentinel"), "unexpected_failure"),
])
@pytest.mark.parametrize("received", [True, False])
async def test_transport_snapshots_failure_before_cleanup(
    public_dns: list[str], error: Exception, reason: str, received: bool,
) -> None:
    content = b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n" if received else b""
    stream = FailingEvidenceStream(content, error, cleanup_error=received)
    network = MemoryNetwork(stream)
    async with httpcore2.AsyncConnectionPool(network_backend=PublicAddressNetworkBackend(network), retries=0) as pool:
        with pytest.raises(PersonalOAuthProviderFailure) as caught:
            await SafeOAuthHttpTransport(pool, address_policy=McpAddressPolicy(require_public_ip=True)).request(request("https://issuer.example/token"))
    assert caught.value.evidence.reason == reason
    expected = {"kind": "http_response", "status_code": 200} if received else {"kind": "no_response"}
    assert caught.value.evidence.downstream_response.model_dump() == expected
    assert "credential-sentinel" not in str(caught.value) + caught.value.evidence.model_dump_json()
    assert len(network.targets) == 1
