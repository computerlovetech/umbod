import errno
import socket
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager


type SocketAddress = tuple[int, int, int, str, tuple[str, int] | tuple[str, int, int, int]]


class ListenerBindError(RuntimeError):
    def __init__(self, name: str, host: str, port: int, failure: OSError) -> None:
        self.name = name
        self.address_in_use = failure.errno == errno.EADDRINUSE
        address = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        reason = {
            errno.EADDRINUSE: "address already in use",
            errno.EADDRNOTAVAIL: "address not available",
            errno.EACCES: "permission denied",
        }.get(failure.errno, "could not open the socket")
        super().__init__(f"Cannot bind the {name} listener at {address}: {reason}.")


_PORT_OPTIONS = {
    "workspace": "--ui-port",
    "local MCP": "--mcp-port",
    "api": "--port or UMBOD_REST_PORT",
    "mcp": "--port or UMBOD_MCP_PORT",
    "administrator-mcp": "UMBOD_MCP_ADMINISTRATOR_PORT",
    "collector": "UMBOD_OTLP_PORT",
    "telemetry": "--port or UMBOD_OTLP_PORT",
}


def format_listener_bind_error(error: ListenerBindError) -> str:
    if not error.address_in_use:
        return str(error)
    option = _PORT_OPTIONS.get(error.name, "the listener configuration")
    return f"{error} Stop the process using that port or choose another with {option}."


def _open_listener(
    resolved: SocketAddress, *, reuse_address: bool, ipv6_only: bool,
) -> socket.socket:
    family, kind, protocol, _, address = resolved
    with ExitStack() as cleanup:
        bound = cleanup.enter_context(socket.socket(family, kind, protocol))
        if sys.platform == "win32":
            bound.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif reuse_address or sys.platform == "linux":
            bound.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if ipv6_only and family == socket.AF_INET6:
            bound.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        bound.bind(address)
        bound.listen(2048)
        bound.setblocking(False)
        cleanup.pop_all()
        return bound


def bind_listener(name: str, host: str, port: int, *, reuse_address: bool) -> socket.socket:
    try:
        resolved = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
        return _open_listener(resolved, reuse_address=reuse_address, ipv6_only=False)
    except OSError as error:
        raise ListenerBindError(name, host, port, error) from None


@contextmanager
def bind_telemetry_sockets(host: str, port: int, *, supervised: bool) -> Iterator[list[socket.socket]]:
    with ExitStack() as stack:
        try:
            family = (socket.AF_INET6 if ":" in host else socket.AF_INET) if supervised else socket.AF_UNSPEC
            resolved = socket.getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
            addresses = resolved[:1] if supervised else dict.fromkeys(resolved)
            sockets = [
                stack.enter_context(_open_listener(address, reuse_address=True, ipv6_only=not supervised))
                for address in addresses
            ]
        except OSError as error:
            raise ListenerBindError("telemetry", host, port, error) from None
        yield sockets
