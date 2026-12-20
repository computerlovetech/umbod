import ipaddress
import socket
import ssl
from collections.abc import Callable, Iterable
from typing import Optional

import anyio
import httpcore2


def validate_public_address(literal: str) -> str:
    address = ipaddress.ip_address(literal)
    if (
        not address.is_global
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
        or getattr(address, "ipv4_mapped", None) is not None
        or "%" in literal
    ):
        raise ValueError("Nonpublic address")
    return literal


async def resolve_checked_addresses(
    host: str, port: int, validate_address: Callable[[str], str],
) -> list[str]:
    answers = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = [validate_address(str(answer[4][0])) for answer in answers]
    if not addresses:
        raise ValueError("No eligible address")
    return addresses


async def resolve_public_addresses(host: str, port: int) -> list[str]:
    return await resolve_checked_addresses(host, port, validate_public_address)


class AddressCheckedNetworkBackend(httpcore2.AsyncNetworkBackend):
    def __init__(self, backend: httpcore2.AsyncNetworkBackend, validate_address: Callable[[str], str]) -> None:
        self._backend = backend
        self._validate_address = validate_address

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float],
        local_address: Optional[str],
        socket_options: Optional[Iterable[tuple[int, int, object]]],
    ) -> httpcore2.AsyncNetworkStream:
        with anyio.fail_after(timeout):
            addresses = await resolve_checked_addresses(host, port, self._validate_address)
            return await self._backend.connect_tcp(
                host=addresses[0],
                port=port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: Optional[float],
        socket_options: Optional[Iterable[tuple[int, int, object]]],
    ) -> httpcore2.AsyncNetworkStream:
        del path, timeout, socket_options
        raise ValueError("Unix sockets are unsupported")

    async def sleep(self, seconds: float) -> None:
        await anyio.sleep(seconds)


class PublicAddressNetworkBackend(AddressCheckedNetworkBackend):
    def __init__(self, backend: httpcore2.AsyncNetworkBackend) -> None:
        super().__init__(backend, validate_public_address)


def public_http_connection_pool(max_connections: int) -> httpcore2.AsyncConnectionPool:
    return checked_http_connection_pool(max_connections, validate_public_address)


def checked_http_connection_pool(
    max_connections: int, validate_address: Callable[[str], str],
) -> httpcore2.AsyncConnectionPool:
    if max_connections <= 0:
        raise ValueError("Connection limit must be positive")
    return httpcore2.AsyncConnectionPool(
        ssl_context=ssl.create_default_context(),
        proxy=None,
        network_backend=AddressCheckedNetworkBackend(httpcore2.AnyIOBackend(), validate_address),
        retries=0,
        max_connections=max_connections,
        max_keepalive_connections=0,
    )
