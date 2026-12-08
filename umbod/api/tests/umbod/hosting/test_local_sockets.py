import socket
from collections.abc import Callable
from errno import EADDRINUSE

import pytest

from umbod.hosting.local_sockets import LOOPBACK, LocalBinding, LocalPort, reserve_local_sockets


@pytest.mark.parametrize("binding", list(LocalBinding))
def test_local_sockets_bind_both_listeners_to_the_selected_interface(
    binding: LocalBinding, unused_tcp_port_factory: Callable[[], int],
) -> None:
    ui_port = unused_tcp_port_factory()
    mcp_port = unused_tcp_port_factory()
    with reserve_local_sockets(LocalPort(ui_port, False), LocalPort(mcp_port, False), binding) as bound:
        assert bound.workspace.getsockname() == (binding.value, ui_port)
        assert bound.mcp.getsockname() == (binding.value, mcp_port)


@pytest.mark.parametrize("occupied_listener", ["workspace", "mcp", "both"])
def test_only_busy_preferred_local_ports_move(
    occupied_listener: str, unused_tcp_port_factory: Callable[[], int],
) -> None:
    with socket.socket() as workspace, socket.socket() as mcp:
        workspace.bind((LOOPBACK, 0))
        workspace.listen()
        mcp.bind((LOOPBACK, 0))
        mcp.listen()
        workspace_busy = occupied_listener in {"workspace", "both"}
        mcp_busy = occupied_listener in {"mcp", "both"}
        ui_port = workspace.getsockname()[1] if workspace_busy else unused_tcp_port_factory()
        mcp_port = mcp.getsockname()[1] if mcp_busy else unused_tcp_port_factory()
        with reserve_local_sockets(LocalPort(ui_port, True), LocalPort(mcp_port, True), LocalBinding.LOOPBACK) as bound:
            assert (bound.ui_port != ui_port) == workspace_busy
            assert (bound.mcp_port != mcp_port) == mcp_busy
            assert bound.ui_port != bound.mcp_port
            for reserved_port in (bound.ui_port, bound.mcp_port):
                with socket.socket() as contender:
                    with pytest.raises(OSError, check=lambda error: error.errno == EADDRINUSE):
                        contender.bind((LOOPBACK, reserved_port))


def test_explicit_mcp_port_takes_priority_over_default_workspace_port(unused_tcp_port: int) -> None:
    with reserve_local_sockets(LocalPort(unused_tcp_port, True), LocalPort(unused_tcp_port, False), LocalBinding.LOOPBACK) as bound:
        assert bound.mcp_port == unused_tcp_port
        assert bound.ui_port != unused_tcp_port


@pytest.mark.skipif(not socket.has_ipv6, reason="IPv6 is unavailable")
def test_local_default_port_does_not_override_a_dual_stack_listener(unused_tcp_port: int) -> None:
    with socket.socket(socket.AF_INET6) as occupied:
        occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        occupied.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        occupied.bind(("::", 0))
        occupied.listen()
        preferred_mcp_port = occupied.getsockname()[1]
        with reserve_local_sockets(LocalPort(unused_tcp_port, False), LocalPort(preferred_mcp_port, True), LocalBinding.LOOPBACK) as bound:
            assert bound.mcp_port != preferred_mcp_port
