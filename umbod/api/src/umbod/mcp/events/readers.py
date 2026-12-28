from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from inspect import Parameter, Signature, signature

from fastmcp.exceptions import AuthorizationError
from fastmcp.server.dependencies import fastmcp_request_ctx
from fastmcp_events import Event, EventBatch, EventPoll, EventsExtension
from mcp.shared.exceptions import MCPError
from mcp_types import INTERNAL_ERROR, INVALID_PARAMS
from pydantic import ValidationError

from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.messaging.event_cursor import InvalidCursor
from umbod.core.messaging.event_reader import EventDefinition, EventReader
from umbod.core.messaging.event_service import EventAccessDenied
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.proxies import Model

from .subscriber import SubscriberIdentity


type ResolveCaller = Callable[[], Awaitable[CallerSnapshot | None]]


def _delivery_model(payload: type[Model], arguments: type[Model]) -> type[Model]:
    if not arguments.model_fields:
        return payload

    def for_subscription(self: Model, **_: object) -> Model:
        return self

    parameters = signature(arguments).parameters.values()
    for_subscription.__signature__ = Signature([Parameter("self", Parameter.POSITIONAL_ONLY), *parameters])
    return type(payload.__name__, (payload,), {"for_subscription": for_subscription})


def register_readers[Q, T](
    events: EventsExtension, identity: SubscriberIdentity, definitions: tuple[EventDefinition[Q, T], ...],
    resolve: ResolveCaller, reader: EventReader[Q, T],
) -> None:
    for definition in definitions:
        model = _delivery_model(definition.payload, definition.arguments)
        events.event(definition.name, description=definition.description)(model)
        events.reader(model)(_authorized_reader(identity, definition, resolve, reader))


def _authorized_reader[Q, T](
    identity: SubscriberIdentity, definition: EventDefinition[Q, T], resolve: ResolveCaller, reader: EventReader[Q, T],
) -> Callable[[EventPoll], Awaitable[EventBatch]]:
    async def authorized(poll: EventPoll) -> EventBatch:
        with event_errors():
            async with identity.reader():
                caller = await resolve()
                if caller is None:
                    raise EventAccessDenied()
                try:
                    arguments = definition.arguments.model_validate(poll.arguments)
                except ValidationError:
                    raise MCPError(INVALID_PARAMS, "Invalid event parameters") from None
                page = await reader.read(
                    caller, definition, arguments, cursor=poll.cursor, max_age_ms=poll.max_age_ms, max_events=poll.max_events,
                )
                return EventBatch(
                    events=[
                        Event(event_id=item.event_id, timestamp=item.occurred_at, data=item.data.model_dump(mode="python"))
                        for item in page.changes
                    ],
                    cursor=page.cursor, truncated=page.truncated, has_more=page.has_more, next_poll_ms=5000,
                )

    return authorized


@contextmanager
def event_errors() -> Iterator[None]:
    try:
        yield
    except (AuthorizationError, EventAccessDenied, PermissionDenied):
        raise MCPError(code=-32024, message="Forbidden") from None
    except InvalidCursor:
        raise MCPError(code=INVALID_PARAMS, message="Invalid cursor") from None
    except SettingsStorageUnavailable:
        context = fastmcp_request_ctx.get()
        if context is not None and context._srctx.method != "events/subscribe":
            raise MCPError(code=-32024, message="Forbidden") from None
        raise MCPError(code=INTERNAL_ERROR, message="Event policy unavailable") from None
    except MCPError as error:
        if error.error.code == INVALID_PARAMS:
            raise MCPError(INVALID_PARAMS, "Invalid event parameters") from None
        if error.error.code == -32023:
            raise MCPError(-32023, "Event or subscription not found") from None
        raise
