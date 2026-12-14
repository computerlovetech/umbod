import asyncio
import socket
import ssl
from dataclasses import dataclass


_HOST = "api.example.test"
_CREDENTIAL = "host-only-token"
_PUBLIC_IPV4 = "8.8.8.8"


class WireWriter:
    def __init__(self) -> None:
        self.transport = self
        self.writes: list[bytes] = []
        self.sent = asyncio.Event()
        self.aborted = False

    def write(self, data: bytes) -> None:
        self.writes.append(data)

    async def drain(self) -> None:
        self.sent.set()

    def abort(self) -> None:
        self.aborted = True


@dataclass(frozen=True)
class ConnectionAttempt:
    address: str
    port: int
    hostname: str
    family: socket.AddressFamily
    flags: int
    tls: ssl.SSLContext


class ControlledNetwork:
    def __init__(self) -> None:
        self.answers = (_PUBLIC_IPV4,)
        self.lookups: list[tuple[str, int, int]] = []
        self.attempts: list[ConnectionAttempt] = []
        self.writers: list[WireWriter] = []
        self.response = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
        self.stall_lookup = False
        self.stall_response = False
        self.fail_connection = False
        self.request_sent = asyncio.Event()

    async def resolve(self, host: str, port: int, *, type: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        self.lookups.append((host, port, type))
        if self.stall_lookup:
            await asyncio.Event().wait()
        return [(socket.AF_INET, type, 0, "", (address, port)) for address in self.answers]

    async def connect(
        self, address: str, port: int, *, ssl: ssl.SSLContext, server_hostname: str,
        family: socket.AddressFamily, flags: int,
    ) -> tuple[asyncio.StreamReader, WireWriter]:
        self.attempts.append(ConnectionAttempt(address, port, server_hostname, family, flags, ssl))
        if self.fail_connection:
            raise OSError(f"Failed: https://{_HOST}/private?token={_CREDENTIAL}")
        writer = WireWriter()
        writer.sent = self.request_sent
        self.writers.append(writer)
        reader = asyncio.StreamReader()
        if not self.stall_response:
            reader.feed_data(self.response)
            reader.feed_eof()
        return reader, writer
