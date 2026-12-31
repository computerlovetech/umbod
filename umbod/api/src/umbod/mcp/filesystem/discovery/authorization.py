from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from enum import Enum, auto
from typing import Protocol

from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError
from fastmcp.resources import ResourceTemplate
from fastmcp.resources.base import ResourceResult
from fastmcp.server.dependencies import fastmcp_request_ctx, get_access_token, get_context
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import Tool, ToolResult
from fastmcp.utilities.authorization import AuthContext
from mcp.types import CallToolRequestParams, ListResourceTemplatesRequest, ListToolsRequest, ReadResourceRequestParams

from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem.authorization import FilesystemIdentityResolver, ResolvedIdentity
from umbod.core.filesystem.authorization.errors import PermissionDenied
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.core.tool_exposure import BuiltinProvider
from umbod.mcp.auth.membership import verified_grant_context
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.tools.registration import ObservedFunctionTool

from ..caller import PublicFilesystemCallers
from ..resources import FilesystemFileResource, FilesystemFileResourceTemplate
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
    "update_filesystem_node",
    "filesystem_begin_upload",
    "filesystem_complete_upload",
    "filesystem_delete_file",
    "filesystem_search_sharing_recipients",
    "filesystem_share",
})


class McpFilesystemSettingsReader(Protocol):
    async def read_mcp_filesystem_enabled(self) -> bool: ...


class Exposure(Enum):
    UNCAPTURED = auto()
    ENABLED = auto()
    MANAGED = auto()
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

        self._tools: dict[str, ObservedFunctionTool] = {}
        self._templates: list[FilesystemFileResourceTemplate] = []

    def register_tool(self, tool: ObservedFunctionTool) -> None:
        if tool.name in FILESYSTEM_TOOL_NAMES:
            self._tools[tool.name] = tool

    def register_template(self, template: FilesystemFileResourceTemplate) -> None:
        self._templates.append(template)
        template.auth = self.authorize_template

    async def authorize_template(self, context: AuthContext) -> bool:
        if context.token is None and get_access_token() is None and fastmcp_request_ctx.get() is None:
            return self.registered(context.component) and not current_request_connector_scope()
        return await self.authorize(context)

    def registered(self, component: object) -> bool:
        if type(component) is ObservedFunctionTool:
            name = getattr(component, "name", None)
            return type(name) is str and self._tools.get(name) is component and component.owner is BuiltinProvider.FILESYSTEM
        return any(
            template.uri_template == FILE_RESOURCE_TEMPLATE and (
                component is template or (
                    type(component) is FilesystemFileResource and component.issued_by(template)
                )
            )
            for template in self._templates
        )

    async def capture(self) -> Exposure:
        if current_request_connector_scope():
            return Exposure.DISABLED
        try:
            caller = self._callers.capture()
            if isinstance(caller, ManagedFilesystemCaller):
                if isinstance(self._callers, PublicFilesystemCallers) and await self._callers.enabled(caller):
                    return Exposure.MANAGED
                return Exposure.DISABLED
            if await self._settings.read_mcp_filesystem_enabled() and isinstance(await self._resolver.resolve(caller), ResolvedIdentity):
                return Exposure.ENABLED
        except (SettingsStorageUnavailable, PermissionDenied):
            return Exposure.DISABLED
        return Exposure.DISABLED

    async def eligible_caller(self) -> CallerSnapshot | None:
        try:
            return await self.event_caller()
        except SettingsStorageUnavailable:
            return None

    async def event_caller(self) -> CallerSnapshot | None:
        if current_request_connector_scope() or not await self._settings.read_mcp_filesystem_enabled():
            return None
        try:
            caller = self._callers.capture()
        except PermissionDenied:
            return None
        if not isinstance(caller, CallerSnapshot):
            return None
        identity = await self._resolver.resolve(caller)
        return caller if isinstance(identity, ResolvedIdentity) else None

    @asynccontextmanager
    async def discovery_operation(self) -> AsyncIterator[Exposure]:
        exposure = await self.exposure()
        token = self._exposure.set(exposure)
        try:
            yield exposure
        finally:
            self._exposure.reset(token)

    async def exposure(self) -> Exposure:
        exposure = self._exposure.get()
        return await self.capture() if exposure is Exposure.UNCAPTURED else exposure

    async def authorize(self, context: AuthContext) -> bool:
        exposure = await self.exposure()
        if exposure is Exposure.MANAGED:
            return self.trusted(context)
        return exposure is Exposure.ENABLED and self.registered(context.component)

    def trusted(self, context: AuthContext) -> bool:
        return (
            type(context) is AuthContext and context.token is not None and context.token is get_access_token()
            and not current_request_connector_scope()
            and self.registered(context.component)
            and isinstance(self._callers, PublicFilesystemCallers)
            and self._callers.server.auth is self._callers.auth
            and verified_grant_context(self._callers.server, context.token) is not None
        )

    async def admits_managed(self, server: FastMCP, context: AuthContext) -> bool:
        if not isinstance(self._callers, PublicFilesystemCallers) or self._callers.server is not server:
            return False
        if type(context) is not AuthContext or type(context.component) not in (
            ObservedFunctionTool, FilesystemFileResourceTemplate, FilesystemFileResource,
        ):
            return False
        if not self.trusted(context):
            return False
        try:
            current = get_context().fastmcp
        except RuntimeError:
            return False
        return current is server and await self.exposure() is Exposure.MANAGED


class FilesystemVisibilityMiddleware(Middleware):
    def __init__(self, visibility: FilesystemToolVisibility) -> None:
        self.visibility = visibility

    async def on_list_resource_templates(
        self,
        context: MiddlewareContext[ListResourceTemplatesRequest],
        call_next: CallNext[ListResourceTemplatesRequest, Sequence[ResourceTemplate]],
    ) -> Sequence[ResourceTemplate]:
        async with self.visibility.discovery_operation() as exposure:
            templates = await call_next(context)
            return [
                template for template in templates
                if template.uri_template != FILE_RESOURCE_TEMPLATE
                or (exposure is not Exposure.DISABLED and self.visibility.registered(template))
            ]

    async def on_list_tools(
        self,
        context: MiddlewareContext[ListToolsRequest],
        call_next: CallNext[ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        async with self.visibility.discovery_operation() as exposure:
            tools = await call_next(context)
            return [
                tool for tool in tools
                if tool.name not in FILESYSTEM_TOOL_NAMES
                or (exposure is not Exposure.DISABLED and self.visibility.registered(tool))
            ]

    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        if context.message.name in FILESYSTEM_TOOL_NAMES:
            async with self.visibility.discovery_operation():
                return await call_next(context)
        return await call_next(context)

    async def on_read_resource(
        self,
        context: MiddlewareContext[ReadResourceRequestParams],
        call_next: CallNext[ReadResourceRequestParams, ResourceResult],
    ) -> ResourceResult:
        if str(context.message.uri).startswith(FILE_RESOURCE_TEMPLATE.removesuffix("{node_id}")):
            async with self.visibility.discovery_operation() as exposure:
                if exposure is Exposure.DISABLED:
                    raise ResourceError(FILESYSTEM_ACCESS_DENIED)
                return await call_next(context)
        return await call_next(context)
