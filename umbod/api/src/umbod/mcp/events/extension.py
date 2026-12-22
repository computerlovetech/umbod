from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastmcp.exceptions import AuthorizationError
from fastmcp.server.extensions import MethodBinding, ServerExtension
from mcp.server.context import ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, RequestParams
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from starlette.requests import Request

from umbod.core.messaging.event_cursor import InvalidCursor
from umbod.core.messaging.event_service import EventAccessDenied
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST, current_request_connector_scope
from umbod.mcp.http_transport import validate_event_headers

from .registry import EventRegistry
from .schemas import ListParams, PollParams


_VERSIONS = frozenset(MODERN_PROTOCOL_VERSIONS)
_EVENT_NOT_FOUND = -32023
_FORBIDDEN = -32024
type EventContext = ServerRequestContext[object, Request]


class Events(ServerExtension):
    identifier = "io.modelcontextprotocol/events"

    def __init__(self, snapshots: McpCallerSnapshotMiddleware, registry: EventRegistry) -> None:
        self._snapshots = snapshots
        self._registry = registry

    def methods(self) -> tuple[MethodBinding, ...]:
        return (
            MethodBinding("events/list", RequestParams, self._list, _VERSIONS),
            MethodBinding("events/poll", RequestParams, self._poll, _VERSIONS),
        )

    @asynccontextmanager
    async def _scope(self, context: EventContext) -> AsyncIterator[None]:
        try:
            if current_request_connector_scope() or (
                context.request is not None and context.request.scope.get(CONNECTOR_SCOPED_HTTP_REQUEST)
            ):
                raise EventAccessDenied()
            async with self._snapshots.extension_scope(context):
                yield
        except (AuthorizationError, EventAccessDenied):
            raise MCPError(code=_FORBIDDEN, message="Forbidden") from None
        except InvalidCursor:
            raise MCPError(code=INVALID_PARAMS, message="Invalid cursor") from None

    async def _list(self, context: EventContext, _: RequestParams) -> dict[str, object]:
        validate_event_headers(context)
        ListParams.model_validate(context.params, by_name=False)
        async with self._scope(context):
            return {"resultType": "complete", "events": await self._registry.catalogue()}

    async def _poll(self, context: EventContext, _: RequestParams) -> dict[str, object]:
        validate_event_headers(context)
        params = PollParams.model_validate(context.params, by_name=False)
        adapter = self._registry.lookup(params.name)
        if adapter is None:
            raise MCPError(code=_EVENT_NOT_FOUND, message="Event not found")
        async with self._scope(context):
            caller = await adapter.eligible_caller()
            if caller is None:
                raise EventAccessDenied()
            return await adapter.poll(caller, params)
