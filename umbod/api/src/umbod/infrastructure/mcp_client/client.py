import ssl
from collections.abc import Callable
from types import TracebackType
from typing import Self, TypedDict, Unpack

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ClientError, ToolError
from mcp import types

from .ports import DownstreamMcpClient, ResultT


class FastMcpClient:
    def __init__(self, client: Client) -> None:
        self._client = client

    @property
    def server_capabilities(self) -> types.ServerCapabilities | None:
        return self._client.server_capabilities

    @property
    def server_info(self) -> types.Implementation | None:
        return self._client.server_info

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        return await self._client.__aexit__(exc_type, exc, traceback)

    async def close(self) -> None:
        await self._client.close()

    async def list_tools(self) -> list[types.Tool]:
        return await self._client.list_tools()

    async def list_prompts(self) -> list[types.Prompt]:
        return await self._client.list_prompts()

    async def list_resources(self) -> list[types.Resource]:
        return await self._client.list_resources()

    async def list_resource_templates(self) -> list[types.ResourceTemplate]:
        return await self._client.list_resource_templates()

    async def list_tools_first_page(self) -> types.ListToolsResult:
        return await self._client.session.list_tools(params=None)

    async def list_tools_page(
        self, params: types.PaginatedRequestParams
    ) -> types.ListToolsResult:
        return await self._client.session.list_tools(params=params)

    async def call_tool_request(
        self, request: types.CallToolRequest, result_type: type[ResultT]
    ) -> ResultT:
        return await self._client.session.send_request(request, result_type)


class _SharedTransportOptions(TypedDict, total=False):
    headers: dict[str, str]
    auth: httpx2.Auth


def create_shared_mcp_client(
    endpoint_url: str,
    tls_verification: ssl.SSLContext | bool | str,
    **transport_options: Unpack[_SharedTransportOptions],
) -> FastMcpClient:
    def http_client_factory(**options: object) -> httpx2.AsyncClient:
        options.setdefault("timeout", httpx2.Timeout(30.0, read=300.0))
        options["follow_redirects"] = False
        options["verify"] = tls_verification
        return httpx2.AsyncClient(**options)

    transport = StreamableHttpTransport(
        url=endpoint_url,
        httpx_client_factory=http_client_factory,
        **transport_options,
    )
    transport.verify = tls_verification
    return FastMcpClient(Client(transport))


def create_personal_mcp_client(
    endpoint_url: str,
    http_client_factory: Callable[..., httpx2.AsyncClient],
    budget: float,
) -> DownstreamMcpClient:
    transport = StreamableHttpTransport(
        endpoint_url, httpx_client_factory=http_client_factory, auth=None,
    )
    return FastMcpClient(
        Client(transport, mode="legacy", timeout=budget, init_timeout=budget, cache=False)
    )


def create_interactive_mcp_client(
    endpoint_url: str, auth: httpx2.Auth
) -> DownstreamMcpClient:
    return FastMcpClient(Client(StreamableHttpTransport(endpoint_url, auth=auth)))


def is_mcp_client_error(error: BaseException) -> bool:
    return isinstance(error, (ClientError, ToolError))
