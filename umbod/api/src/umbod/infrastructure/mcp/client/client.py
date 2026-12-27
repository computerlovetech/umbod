import ssl
from collections.abc import Callable, Mapping
from types import TracebackType
from typing import Annotated, Self, TypedDict, Unpack

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ClientError, ToolError
from mcp import types
from pydantic import BeforeValidator

from umbod.infrastructure.http.propagation import TracedMcpHttpClient

from .ports import DownstreamMcpClient, ResultT


def _without_non_boolean_read_hint(tool: object) -> object:
    if not isinstance(tool, Mapping):
        return tool
    annotations = tool.get("annotations")
    if not isinstance(annotations, Mapping) or isinstance(annotations.get("readOnlyHint"), bool):
        return tool
    return {**tool, "annotations": {key: value for key, value in annotations.items() if key != "readOnlyHint"}}


class _ReadHintToolListing(types.ListToolsResult):
    tools: list[Annotated[types.Tool, BeforeValidator(_without_non_boolean_read_hint)]]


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
        tools: list[types.Tool] = []
        cursors: set[str] = set()
        page = await self.list_tools_first_page()
        for _ in range(250):
            tools.extend(page.tools)
            cursor = page.next_cursor
            if cursor is None or cursor in cursors:
                return tools
            cursors.add(cursor)
            if len(cursors) < 250:
                page = await self.list_tools_page(types.PaginatedRequestParams(cursor=cursor))
        raise RuntimeError("Reached the downstream MCP tools/list pagination limit.")

    async def list_prompts(self) -> list[types.Prompt]:
        return await self._client.list_prompts()

    async def list_resources(self) -> list[types.Resource]:
        return await self._client.list_resources()

    async def list_resource_templates(self) -> list[types.ResourceTemplate]:
        return await self._client.list_resource_templates()

    async def list_tools_first_page(self) -> types.ListToolsResult:
        return await self._list_tool_page(types.ListToolsRequest())

    async def list_tools_page(
        self, params: types.PaginatedRequestParams
    ) -> types.ListToolsResult:
        return await self._list_tool_page(types.ListToolsRequest(params=params))

    async def _list_tool_page(self, request: types.ListToolsRequest) -> types.ListToolsResult:
        session = self._client.session
        result = await session.send_request(request, _ReadHintToolListing)
        complete = (request.params is None or request.params.cursor is None) and result.next_cursor is None
        return session._absorb_tool_listing(result, complete=complete)

    async def call_tool_request(
        self, request: types.CallToolRequest, result_type: type[ResultT]
    ) -> ResultT:
        return await self._client.session.send_request(request, result_type)


class _ProbeHttpClient(TracedMcpHttpClient):
    async def send(self, request: httpx2.Request, **options: object) -> httpx2.Response:
        response = await super().send(request, **options)
        if request.method == "POST" and response.status_code in (401, 403, 503):
            await response.aclose()
            raise httpx2.HTTPStatusError("Discovery rejected", request=request, response=response)
        return response


class _SharedTransportOptions(TypedDict, total=False):
    headers: dict[str, str]
    auth: httpx2.Auth


def create_shared_mcp_client(
    endpoint_url: str,
    tls_verification: ssl.SSLContext | bool | str,
    *,
    probe: bool,
    **transport_options: Unpack[_SharedTransportOptions],
) -> FastMcpClient:
    def http_client_factory(**options: object) -> httpx2.AsyncClient:
        options.setdefault("timeout", httpx2.Timeout(30.0, read=300.0))
        options["follow_redirects"] = False
        options["verify"] = tls_verification
        client_type = _ProbeHttpClient if probe else TracedMcpHttpClient
        return client_type(**options)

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
    return create_shared_mcp_client(endpoint_url, True, probe=False, auth=auth)


def is_mcp_client_error(error: BaseException) -> bool:
    return isinstance(error, (ClientError, ToolError))
