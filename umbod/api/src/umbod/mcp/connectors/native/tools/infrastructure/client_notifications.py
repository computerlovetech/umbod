import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from mcp.server.connection import Connection


logger = logging.getLogger(__name__)


def _observe_notification_delivery(task: asyncio.Future[None]) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("MCP list-change notification delivery failed")


class ToolListChangedClientNotifier(Middleware):
    def __init__(self) -> None:
        self._connections: set[Connection] = set()

    async def on_initialize(
        self,
        context: MiddlewareContext[Any],
        call_next: CallNext[Any, Any],
    ) -> Any:
        result = await call_next(context)
        fastmcp_context = context.fastmcp_context
        if fastmcp_context is not None:
            connection = fastmcp_context.session._connection
            if connection.has_standalone_channel and connection not in self._connections:
                self._connections.add(connection)
                connection.exit_stack.callback(self._connections.discard, connection)
        return result

    def notify_tool_list_changed(self) -> bool:
        return self._schedule(Connection.send_tool_list_changed)

    def notify_prompt_list_changed(self) -> bool:
        return self._schedule(Connection.send_prompt_list_changed)

    def notify_resource_list_changed(self) -> bool:
        return self._schedule(Connection.send_resource_list_changed)

    def _schedule(self, send: Callable[[Connection], Coroutine[Any, Any, None]]) -> bool:
        if not self._connections:
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        for connection in tuple(self._connections):
            task = loop.create_task(send(connection))
            task.add_done_callback(_observe_notification_delivery)
        return True


def install_tool_list_changed_notifier(mcp: FastMCP) -> ToolListChangedClientNotifier:
    notifier = ToolListChangedClientNotifier()
    mcp.add_middleware(notifier)
    return notifier
