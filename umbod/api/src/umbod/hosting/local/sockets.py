from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from socket import socket

from umbod.config import defaults
from umbod.hosting.transport.sockets import ListenerBindError, bind_listener

class LocalBinding(StrEnum):
    LOOPBACK = "127.0.0.1"
    CONTAINER = "0.0.0.0"


LOOPBACK = LocalBinding.LOOPBACK.value
_METRICS_PORTS = frozenset({defaults.REST_METRICS_PORT, defaults.MCP_METRICS_PORT})


@dataclass(frozen=True)
class LocalPort:
    preferred: int
    allow_fallback: bool


@dataclass(frozen=True)
class LocalSockets:
    workspace: socket
    mcp: socket

    @property
    def bind_host(self) -> str:
        return self.workspace.getsockname()[0]

    @property
    def ui_port(self) -> int:
        return self.workspace.getsockname()[1]

    @property
    def mcp_port(self) -> int:
        return self.mcp.getsockname()[1]


def _bind_available_port(name: str, binding: LocalBinding, excluded: frozenset[int]) -> socket:
    with ExitStack() as skipped:
        while True:
            bound = bind_listener(name, binding, 0, reuse_address=False)
            if bound.getsockname()[1] not in excluded:
                return bound
            skipped.enter_context(bound)


@contextmanager
def reserve_local_sockets(
    ui_port: LocalPort, mcp_port: LocalPort, binding: LocalBinding,
) -> Iterator[LocalSockets]:
    if not ui_port.allow_fallback and not mcp_port.allow_fallback and ui_port.preferred == mcp_port.preferred:
        raise ValueError("--ui-port and --mcp-port must use different ports.")

    requested = {"workspace": ui_port, "local MCP": mcp_port}
    bound: dict[str, socket] = {}
    with ExitStack() as stack:
        for name in sorted(requested, key=lambda name: requested[name].allow_fallback):
            port = requested[name]
            try:
                bound[name] = stack.enter_context(bind_listener(name, binding, port.preferred, reuse_address=False))
            except ListenerBindError as error:
                if not port.allow_fallback or not error.address_in_use:
                    raise
        for name in requested.keys() - bound.keys():
            bound[name] = stack.enter_context(_bind_available_port(name, binding, _METRICS_PORTS))
        yield LocalSockets(workspace=bound["workspace"], mcp=bound["local MCP"])
