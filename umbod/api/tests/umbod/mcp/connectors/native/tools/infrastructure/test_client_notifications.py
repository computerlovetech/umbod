import asyncio
from collections.abc import Callable

import mcp.types as mt
import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.messages import MessageHandler
from mcp.server.connection import Connection

from umbod.mcp.connectors.native.tools.infrastructure.client_notifications import (
    ToolListChangedClientNotifier,
    install_tool_list_changed_notifier,
)


class ListChanges(MessageHandler):
    def __init__(self) -> None:
        self.methods: asyncio.Queue[str] = asyncio.Queue()

    async def on_notification(self, message: mt.ServerNotification) -> None:
        self.methods.put_nowait(message.method)


@pytest.mark.asyncio
@pytest.mark.parametrize(('notify', 'method'), [
    (ToolListChangedClientNotifier.notify_tool_list_changed, 'notifications/tools/list_changed'),
    (ToolListChangedClientNotifier.notify_prompt_list_changed, 'notifications/prompts/list_changed'),
    (ToolListChangedClientNotifier.notify_resource_list_changed, 'notifications/resources/list_changed'),
])
async def test_list_change_reaches_connected_client_and_evicts_disconnected_client(
    notify: Callable[[ToolListChangedClientNotifier], bool], method: str,
) -> None:
    server = FastMCP('list-changes')
    notifier = install_tool_list_changed_notifier(server)
    handler = ListChanges()

    async with Client(server, message_handler=handler, mode='legacy'):
        assert notify(notifier)
        assert await asyncio.wait_for(handler.methods.get(), timeout=1) == method

    assert not notify(notifier)


@pytest.mark.asyncio
async def test_notification_send_failure_is_sanitized_and_does_not_evict_connection(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    server = FastMCP('list-changes')
    notifier = install_tool_list_changed_notifier(server)
    handler = ListChanges()
    attempted = asyncio.Event()
    send = Connection.send_tool_list_changed

    async def fail_once(connection: Connection) -> None:
        if not attempted.is_set():
            attempted.set()
            raise OSError('private notification error')
        await send(connection)

    monkeypatch.setattr(Connection, 'send_tool_list_changed', fail_once)
    async with Client(server, message_handler=handler, mode='legacy'):
        assert notifier.notify_tool_list_changed()
        await asyncio.wait_for(attempted.wait(), timeout=1)
        assert notifier.notify_tool_list_changed()
        assert await asyncio.wait_for(handler.methods.get(), timeout=1) == 'notifications/tools/list_changed'

    assert 'MCP list-change notification delivery failed' in caplog.text
    assert 'private notification error' not in caplog.text
    assert not notifier.notify_tool_list_changed()
