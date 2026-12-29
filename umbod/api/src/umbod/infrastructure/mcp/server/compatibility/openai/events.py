from dataclasses import replace

from fastmcp.server.dependencies import fastmcp_request_ctx
from fastmcp.server.extensions import ExtensionRequestHandler
from fastmcp_events.models import (
    ListEventsResult, SubscribeEventsParams, SubscribeEventsResult, UnsubscribeEventsParams, UnsubscribeEventsResult,
)
from mcp.server.context import HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_NAME_HEADER, encode_header_value
from mcp_types import INVALID_PARAMS, RequestParams
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS
from starlette.requests import Request

from ..composition import Contribution

type EventContext = ServerRequestContext[object, Request]


async def _webhook(
    handler: ExtensionRequestHandler, context: EventContext, params: SubscribeEventsParams | UnsubscribeEventsParams,
) -> HandlerResult:
    request = context.request
    if context.protocol_version not in HANDSHAKE_PROTOCOL_VERSIONS or request is None or MCP_NAME_HEADER in request.headers:
        return await handler(context, params)
    headers = [*request.headers.raw, (MCP_NAME_HEADER.encode(), encode_header_value(params.name).encode())]
    adapted = Request({**request.scope, "headers": headers}, request.receive)
    current = fastmcp_request_ctx.get()
    if current is None:
        raise RuntimeError("Missing FastMCP request context")
    with fastmcp_request_ctx.set(replace(current, request=adapted)):
        return await handler(context, params)


async def _subscribe(
    handler: ExtensionRequestHandler, context: EventContext, params: SubscribeEventsParams,
) -> HandlerResult:
    try:
        result = await _webhook(handler, context, params)
    except MCPError as error:
        if error.error.code != -32027:
            raise
        raise MCPError(-32015, "Callback verification failed", data=error.error.data) from None
    if isinstance(result, SubscribeEventsResult) and result.cursor is None:
        return {**result.model_dump(by_alias=True, exclude_none=True, mode="json"), "cursor": None}
    return result


async def _unsubscribe(
    handler: ExtensionRequestHandler, context: EventContext, params: UnsubscribeEventsParams,
) -> HandlerResult:
    delivery = (context.params or {}).get("delivery", {})
    if "mode" not in delivery:
        return await _webhook(handler, context, params)
    if delivery["mode"] != "webhook":
        raise MCPError(INVALID_PARAMS, "Invalid event parameters")
    try:
        await _webhook(handler, context, params)
    except MCPError as error:
        if error.error.code != -32023 or error.error.data != {"kind": "subscription"}:
            raise
    return {} if context.protocol_version in HANDSHAKE_PROTOCOL_VERSIONS else UnsubscribeEventsResult()


def _adapt_events(handler: ExtensionRequestHandler) -> ExtensionRequestHandler:
    async def adapted(context: EventContext, params: RequestParams) -> HandlerResult:
        if isinstance(params, SubscribeEventsParams):
            return await _subscribe(handler, context, params)
        if isinstance(params, UnsubscribeEventsParams):
            return await _unsubscribe(handler, context, params)
        result = await handler(context, params)
        if isinstance(result, ListEventsResult) and context.protocol_version in HANDSHAKE_PROTOCOL_VERSIONS:
            result.events = [item.model_copy(update={"delivery": ["webhook"]}) for item in result.events]
        return result

    return adapted


OPENAI_EVENTS = Contribution(
    capabilities=frozenset({"events"}),
    method_versions=frozenset(
        (method, version)
        for method in ("events/list", "events/subscribe", "events/unsubscribe")
        for version in HANDSHAKE_PROTOCOL_VERSIONS
    ),
    adapters=(_adapt_events,),
)
