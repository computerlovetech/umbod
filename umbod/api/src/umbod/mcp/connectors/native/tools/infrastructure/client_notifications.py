import asyncio
import logging
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from mcp.server.connection import Connection


logger = logging.getLogger(__name__)


type ListChangeSender = Callable[[], Coroutine[Any, Any, None]]


class _ListChangeDelivery:
    def __init__(self) -> None:
        self._pending: dict[ListChangeSender, asyncio.Task[None]] = {}
        self._again: set[ListChangeSender] = set()

    def schedule(self, loop: asyncio.AbstractEventLoop, send: ListChangeSender) -> None:
        if send in self._pending:
            self._again.add(send)
            return
        task = loop.create_task(self._deliver(send))
        self._pending[send] = task
        task.add_done_callback(partial(self._completed, send))

    async def _deliver(self, send: ListChangeSender) -> None:
        self._again.discard(send)
        await send()

    def _completed(self, send: ListChangeSender, task: asyncio.Task[None]) -> None:
        self._pending.pop(send, None)
        if task.cancelled():
            self._again.discard(send)
            return
        if task.exception() is not None:
            logger.warning("MCP list-change notification delivery failed")
        if send in self._again:
            self._again.remove(send)
            self.schedule(task.get_loop(), send)

    async def close(self) -> None:
        self._again.clear()
        tasks = tuple(self._pending.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class ToolListChangedClientNotifier(Middleware):
    def __init__(self, server: FastMCP) -> None:
        self._server = server
        self._refreshing = ContextVar[bool]('refreshing_capability_lists', default=False)
        self._subscriptions = _ListChangeDelivery()
        self._connections: dict[Connection, _ListChangeDelivery] = {}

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
                self._connections[connection] = _ListChangeDelivery()
                connection.exit_stack.push_async_callback(self._disconnect, connection)
        return result

    async def _disconnect(self, connection: Connection) -> None:
        await self._connections.pop(connection).close()

    async def stop(self) -> None:
        await self._subscriptions.close()
        for delivery in tuple(self._connections.values()):
            await delivery.close()

    @contextmanager
    def refresh_capability_lists(self) -> Iterator[None]:
        with self._refreshing.set(True):
            yield
        self.notify_tool_list_changed()
        self.notify_prompt_list_changed()
        self.notify_resource_list_changed()

    def notify_tool_list_changed(self) -> bool:
        return self._schedule(self._server.notify_tools_changed, lambda connection: connection.send_tool_list_changed)

    def notify_prompt_list_changed(self) -> bool:
        return self._schedule(self._server.notify_prompts_changed, lambda connection: connection.send_prompt_list_changed)

    def notify_resource_list_changed(self) -> bool:
        return self._schedule(self._server.notify_resources_changed, lambda connection: connection.send_resource_list_changed)

    def _schedule(
        self,
        publish: ListChangeSender,
        legacy_sender: Callable[[Connection], ListChangeSender],
    ) -> bool:
        if self._refreshing.get():
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        self._subscriptions.schedule(loop, publish)
        for connection, delivery in tuple(self._connections.items()):
            delivery.schedule(loop, legacy_sender(connection))
        return True


def install_tool_list_changed_notifier(mcp: FastMCP) -> ToolListChangedClientNotifier:
    notifier = ToolListChangedClientNotifier(mcp)
    mcp.add_middleware(notifier)
    return notifier
