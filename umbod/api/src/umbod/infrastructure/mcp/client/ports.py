from types import TracebackType
from typing import Protocol, Self, TypeVar

from mcp import types


ResultT = TypeVar("ResultT", bound=types.CallToolResult)


class DownstreamMcpClient(Protocol):
    @property
    def server_capabilities(self) -> types.ServerCapabilities | None: ...

    @property
    def server_info(self) -> types.Implementation | None: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...

    async def close(self) -> None: ...

    async def list_tools(self) -> list[types.Tool]: ...

    async def list_prompts(self) -> list[types.Prompt]: ...

    async def list_resources(self) -> list[types.Resource]: ...

    async def list_resource_templates(self) -> list[types.ResourceTemplate]: ...

    async def list_tools_first_page(self) -> types.ListToolsResult: ...

    async def list_tools_page(
        self, params: types.PaginatedRequestParams
    ) -> types.ListToolsResult: ...

    async def call_tool_request(
        self, request: types.CallToolRequest, result_type: type[ResultT]
    ) -> ResultT: ...
