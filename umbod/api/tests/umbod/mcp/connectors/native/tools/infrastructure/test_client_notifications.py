import asyncio
from collections.abc import Callable
from typing import Any

import httpx2
import mcp.types as mt
import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.messages import MessageHandler
from fastmcp.client.transports import StreamableHttpTransport
from mcp.client.subscriptions import PromptsListChanged, ResourcesListChanged, ToolsListChanged
from mcp.server.connection import Connection

from tests.support.mcp_http import streaming_transport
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
@pytest.mark.parametrize(('notify', 'method', 'event'), [
    (ToolListChangedClientNotifier.notify_tool_list_changed, 'notifications/tools/list_changed', ToolsListChanged),
    (ToolListChangedClientNotifier.notify_prompt_list_changed, 'notifications/prompts/list_changed', PromptsListChanged),
    (ToolListChangedClientNotifier.notify_resource_list_changed, 'notifications/resources/list_changed', ResourcesListChanged),
])
async def test_list_changes_reach_both_protocols_and_survive_legacy_disconnect(
    notify: Callable[[ToolListChangedClientNotifier], bool], method: str, event: type,
) -> None:
    server = FastMCP('list-changes')
    notifier = install_tool_list_changed_notifier(server)
    handler = ListChanges()

    async with (
        streaming_transport(server.http_app(), 'test') as transport,
        Client(transport) as modern,
        modern.listen(tools_list_changed=True, prompts_list_changed=True, resources_list_changed=True) as changes,
    ):
        connected = asyncio.Event()

        async def watch_channel(response: httpx2.Response) -> None:
            if response.request.method == 'GET' and response.status_code == 200:
                connected.set()

        def http_client(**kwargs: Any) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(event_hooks={'response': [watch_channel]}, **kwargs)

        legacy = StreamableHttpTransport(transport.url, httpx_client_factory=http_client)
        async with Client(legacy, message_handler=handler, mode='legacy'):
            await asyncio.wait_for(connected.wait(), timeout=5)
            assert notify(notifier)
            async with asyncio.timeout(5):
                assert await handler.methods.get() == method
                assert isinstance(await anext(changes), event)
        assert notify(notifier)
        async with asyncio.timeout(5):
            assert isinstance(await anext(changes), event)
        assert handler.methods.empty()


@pytest.mark.asyncio
async def test_slow_legacy_session_coalesces_changes_and_cancels_on_disconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FastMCP('slow-session')
    notifier = install_tool_list_changed_notifier(server)
    started = asyncio.Event()
    release = asyncio.Event()
    cancelled = asyncio.Event()
    attempts = 0

    async def blocked_send(connection: Connection) -> None:
        nonlocal attempts
        attempts += 1
        started.set()
        try:
            await release.wait()
            release.clear()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(Connection, 'send_tool_list_changed', blocked_send)
    async with asyncio.timeout(5), Client(server) as modern, modern.listen(tools_list_changed=True) as changes:
        async with Client(server, mode='legacy'):
            notifier.notify_tool_list_changed()
            await started.wait()
            assert isinstance(await anext(changes), ToolsListChanged)
            started.clear()
            for _ in range(20):
                notifier.notify_tool_list_changed()
            assert isinstance(await anext(changes), ToolsListChanged)
            assert attempts == 1
            release.set()
            await started.wait()
        await cancelled.wait()
        assert attempts == 2


@pytest.mark.asyncio
async def test_failed_refresh_does_not_publish_partial_lists() -> None:
    server = FastMCP('refresh')
    notifier = install_tool_list_changed_notifier(server)

    def fail_refresh() -> None:
        with notifier.refresh_capability_lists():
            notifier.notify_tool_list_changed()
            raise RuntimeError('refresh failed')

    async with (
        Client(server) as client,
        client.listen(tools_list_changed=True, prompts_list_changed=True) as changes,
    ):
        with pytest.raises(RuntimeError, match='refresh failed'):
            fail_refresh()
        notifier.notify_resource_list_changed()
        notifier.notify_prompt_list_changed()
        async with asyncio.timeout(5):
            assert isinstance(await anext(changes), PromptsListChanged)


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
    assert handler.methods.empty()
