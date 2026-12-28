from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from enum import Enum, auto
from typing import Protocol

from fastmcp.exceptions import ResourceError
from fastmcp.resources import ResourceTemplate
from fastmcp.resources.base import ResourceResult
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import Tool
from fastmcp.utilities.authorization import AuthContext
from mcp.types import ListResourceTemplatesRequest, ListToolsRequest, ReadResourceRequestParams

from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem.authorization import FilesystemIdentityResolver, ResolvedIdentity
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.mcp.connector_scope import current_request_connector_scope

from ..errors import FILESYSTEM_ACCESS_DENIED
from ..nodes.links import FILE_RESOURCE_TEMPLATE
from ..ports import FilesystemCallerCapture


FILESYSTEM_TOOL_NAMES = frozenset({
    "filesystem_browse",
    "get_filesystem_node",
    "list_filesystem_children",
    "create_filesystem_file",
    "create_filesystem_directory",
    "filesystem_replace_content",
    "filesystem_upload",
    "filesystem_begin_upload",
    "filesystem_complete_upload",
    "update_filesystem_node",
    "filesystem_delete_file",
    "filesystem_search_sharing_recipients",
    "filesystem_share",
})


class McpFilesystemSettingsReader(Protocol):
    async def read_mcp_filesystem_enabled(self) -> bool: ...


class Exposure(Enum):
    UNCAPTURED = auto()
    ENABLED = auto()
    DISABLED = auto()


class FilesystemToolVisibility:
    def __init__(
        self, callers: FilesystemCallerCapture, settings: McpFilesystemSettingsReader,
        resolver: FilesystemIdentityResolver,
    ) -> None:
        self._callers = callers
        self._settings = settings
        self._resolver = resolver
        self._exposure: ContextVar[Exposure] = ContextVar("filesystem_exposure", default=Exposure.UNCAPTURED)

    async def capture(self) -> Exposure:
        return Exposure.ENABLED if await self.eligible_caller() is not None else Exposure.DISABLED

    async def eligible_caller(self) -> CallerSnapshot | None:
        try:
            return await self.event_caller()
        except SettingsStorageUnavailable:
            return None

    async def event_caller(self) -> CallerSnapshot | None:
        if current_request_connector_scope() or not await self._settings.read_mcp_filesystem_enabled():
            return None
        caller = self._callers.capture()
        identity = await self._resolver.resolve(caller)
        return caller if isinstance(identity, ResolvedIdentity) else None

    @asynccontextmanager
    async def discovery_operation(self) -> AsyncIterator[Exposure]:
        exposure = await self.capture()
        token = self._exposure.set(exposure)
        try:
            yield exposure
        finally:
            self._exposure.reset(token)

    async def authorize(self, _context: AuthContext) -> bool:
        exposure = self._exposure.get()
        if exposure is Exposure.UNCAPTURED:
            exposure = await self.capture()
        return exposure is Exposure.ENABLED


class FilesystemVisibilityMiddleware(Middleware):
    def __init__(self, visibility: FilesystemToolVisibility) -> None:
        self._visibility = visibility

    async def on_list_resource_templates(
        self,
        context: MiddlewareContext[ListResourceTemplatesRequest],
        call_next: CallNext[ListResourceTemplatesRequest, Sequence[ResourceTemplate]],
    ) -> Sequence[ResourceTemplate]:
        async with self._visibility.discovery_operation() as exposure:
            templates = await call_next(context)
            if exposure is Exposure.ENABLED:
                return templates
            return [template for template in templates if template.uri_template != FILE_RESOURCE_TEMPLATE]

    async def on_list_tools(
        self,
        context: MiddlewareContext[ListToolsRequest],
        call_next: CallNext[ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        async with self._visibility.discovery_operation() as exposure:
            tools = await call_next(context)
            if exposure is Exposure.ENABLED:
                return tools
            return [tool for tool in tools if tool.name not in FILESYSTEM_TOOL_NAMES]

    async def on_read_resource(
        self,
        context: MiddlewareContext[ReadResourceRequestParams],
        call_next: CallNext[ReadResourceRequestParams, ResourceResult],
    ) -> ResourceResult:
        if str(context.message.uri).startswith(FILE_RESOURCE_TEMPLATE.removesuffix("{node_id}")):
            if await self._visibility.capture() is not Exposure.ENABLED:
                raise ResourceError(FILESYSTEM_ACCESS_DENIED)
        return await call_next(context)
