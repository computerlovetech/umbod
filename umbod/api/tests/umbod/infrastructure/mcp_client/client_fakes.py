from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from umbod.infrastructure.mcp_client.client import FastMcpClient
from umbod.infrastructure.mcp_client.proxy import DownstreamMcpProxyClient


def wrap_proxy_client(client: Client) -> DownstreamMcpProxyClient:
    return DownstreamMcpProxyClient(FastMcpClient(client))


def shared_http_transport(client: FastMcpClient | DownstreamMcpProxyClient) -> StreamableHttpTransport:
    session = client._session if isinstance(client, DownstreamMcpProxyClient) else client
    transport = session._client.transport
    assert isinstance(transport, StreamableHttpTransport)
    return transport
