from collections.abc import Callable

import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from umbod.infrastructure.mcp.client import client as mcp_client
from umbod.infrastructure.mcp.client.client import FastMcpClient
from umbod.infrastructure.mcp.client.proxy import DownstreamMcpProxyClient


def wrap_proxy_client(client: Client) -> DownstreamMcpProxyClient:
    return DownstreamMcpProxyClient(FastMcpClient(client))


def shared_http_transport(
    create: Callable[[], FastMcpClient | DownstreamMcpProxyClient],
) -> StreamableHttpTransport:
    transports: list[StreamableHttpTransport] = []

    def record_client(transport: StreamableHttpTransport) -> Client:
        transports.append(transport)
        return Client(transport)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mcp_client, "Client", record_client)
        create()
    transport, = transports
    assert isinstance(transport, StreamableHttpTransport)
    return transport
