from dataclasses import replace
from typing import Any
from uuid import UUID

from fastmcp.server.extensions import MethodBinding
from fastmcp.utilities.pagination import CursorState
from fastmcp_events import EventsExtension, ListEventsResult, WebhookDelivery
from fastmcp_events.models import ListEventsParams, SubscribeEventsParams, UnsubscribeEventsParams
from mcp.server.context import ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, RequestParams
from pydantic import TypeAdapter
from starlette.requests import Request

from umbod.core.filesystem.events.declarations import FILESYSTEM_EVENTS
from umbod.core.messaging.event_service import EventAccessDenied
from umbod.core.messaging.routed_declarations import ROUTED_EVENTS
from umbod.infrastructure import ServerCompatibility
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware
from umbod.mcp.http_transport import public_request, validate_event_headers
from umbod.proxies import PydanticModel

from .filesystem import FilesystemEvents
from .original_catalogue import original_catalogue
from .readers import event_errors
from .routed import RoutedEvents
from .subscriber import SubscriberIdentity


type EventContext = ServerRequestContext[object, Request]
_NODE_ID = TypeAdapter(UUID)
_FILESYSTEM_NAMES = frozenset(event.name for event in FILESYSTEM_EVENTS)
_ROUTED_NAMES = frozenset(event.name for event in ROUTED_EVENTS)


def _parameters(binding: MethodBinding, context: EventContext) -> PydanticModel:
    raw = context.params or {}
    fields = binding.params_type.model_fields
    if raw.keys() - {field.alias or name for name, field in fields.items()}:
        raise MCPError(INVALID_PARAMS, "Invalid event parameters")
    if any(key in raw and raw[key] is None for key in ("maxEvents", "maxAgeMs")):
        raise MCPError(INVALID_PARAMS, "Invalid event limit")
    try:
        params = binding.params_type.model_validate(raw, strict=True, by_name=False)
        if isinstance(params, ListEventsParams) and params.cursor is not None:
            CursorState.decode(params.cursor)
        if isinstance(params, (SubscribeEventsParams, UnsubscribeEventsParams)) and params.name in _FILESYSTEM_NAMES:
            arguments = params.arguments or {}
            if "node_id" in arguments:
                arguments["node_id"] = str(_NODE_ID.validate_python(arguments["node_id"]))
    except ValueError:
        raise MCPError(INVALID_PARAMS, "Invalid event parameters") from None
    return params


class PublicEvents(EventsExtension):
    def __init__(
        self, delivery: WebhookDelivery, snapshots: McpCallerSnapshotMiddleware,
        filesystem: FilesystemEvents, routed: RoutedEvents, compatibility: ServerCompatibility,
    ) -> None:
        super().__init__(push=False, webhooks=delivery)
        self._compatibility = compatibility
        self._identity = SubscriberIdentity(snapshots)
        self._filesystem = filesystem
        self._routed = routed
        filesystem.register(self, self._identity)
        routed.register(self, self._identity)

    def methods(self) -> tuple[MethodBinding, ...]:
        guarded = tuple(self._guard(binding) for binding in super().methods() if binding.method != "events/stream")
        return self._compatibility.bindings(guarded)

    def _guard(self, binding: MethodBinding) -> MethodBinding:
        handler = self._compatibility.adapt(binding.handler)

        async def guarded(context: EventContext, _: RequestParams) -> PydanticModel | dict[str, Any] | None:
            validate_event_headers(context)
            with event_errors():
                if not public_request(context):
                    raise EventAccessDenied()
                async with self._identity.foreground(context):
                    params = _parameters(binding, context)
                    if isinstance(params, UnsubscribeEventsParams):
                        await self._check_cancellation(params.name)
                    if isinstance(params, ListEventsParams) and self._compatibility.resolve(context).uses_original_catalogue:
                        result = original_catalogue(params)
                    else:
                        result = await handler(context, params)
                    if isinstance(result, ListEventsResult):
                        visible = await self._visible_names()
                        result.events = [item for item in result.events if item.name in visible]
                    return result

        return replace(binding, params_type=RequestParams, handler=guarded)

    async def _check_cancellation(self, name: str) -> None:
        if name in _FILESYSTEM_NAMES and not await self._filesystem.visible():
            raise EventAccessDenied()
        if name in _ROUTED_NAMES and await self._routed.eligible_caller() is None:
            raise EventAccessDenied()

    async def _visible_names(self) -> set[str]:
        names: set[str] = set()
        if await self._filesystem.visible():
            names.update(_FILESYSTEM_NAMES)
        if await self._routed.eligible_caller() is not None:
            names.update(_ROUTED_NAMES)
        if not names:
            raise EventAccessDenied()
        return names
