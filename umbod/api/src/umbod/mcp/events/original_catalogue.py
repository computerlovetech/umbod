from typing import Any

from fastmcp_events import EventType, ListEventsResult
from fastmcp_events.models import ListEventsParams
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS

from umbod.core.filesystem.events.declarations import FILESYSTEM_EVENTS, ChildChange, FileChange, NodeArguments
from umbod.core.messaging.routed_declarations import ROUTED_EVENTS, Message
from umbod.proxies import Model


def _original_title(model: type[Model]) -> str:
    if model is NodeArguments:
        return "Subscription"
    if issubclass(model, FileChange):
        return "FileChange"
    if issubclass(model, ChildChange):
        return "DirectoryChange"
    if issubclass(model, Message):
        return "Message"
    return model.__name__.removesuffix("Arguments")


def _schema(model: type[Model]) -> dict[str, Any]:
    return {**model.model_json_schema(), "title": _original_title(model)}


def original_catalogue(params: ListEventsParams) -> ListEventsResult:
    if params.cursor is not None:
        raise MCPError(INVALID_PARAMS, "Invalid event parameters")
    return ListEventsResult(events=[
        EventType(
            name=definition.name,
            description=definition.description,
            delivery=["poll", "webhook"],
            input_schema=_schema(definition.arguments),
            payload_schema=_schema(definition.payload),
        )
        for definition in (*FILESYSTEM_EVENTS, *ROUTED_EVENTS)
    ])
