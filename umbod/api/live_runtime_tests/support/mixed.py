import asyncio
import base64
import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from fastmcp import Client
from fastmcp.apps import UI_MIME_TYPE
from fastmcp.client.messages import MessageHandler
from mcp.shared.exceptions import MCPError
from mcp.types import (
    CallToolResult, ElicitResult, InputRequiredResult, PromptListChangedNotification, ResourceListChangedNotification,
    TextContent, TextResourceContents, ToolListChangedNotification,
)

from live_runtime_tests.support.sdk import business_schema
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name


class ListChanges(MessageHandler):
    def __init__(self) -> None:
        self.tools = asyncio.Event()
        self.prompts = asyncio.Event()
        self.resources = asyncio.Event()

    def clear(self) -> None:
        self.tools.clear()
        self.prompts.clear()
        self.resources.clear()

    async def wait(self) -> None:
        async with asyncio.timeout(15):
            await asyncio.gather(self.tools.wait(), self.prompts.wait(), self.resources.wait())

    async def on_tool_list_changed(self, message: ToolListChangedNotification) -> None:
        self.tools.set()

    async def on_prompt_list_changed(self, message: PromptListChangedNotification) -> None:
        self.prompts.set()

    async def on_resource_list_changed(self, message: ResourceListChangedNotification) -> None:
        self.resources.set()


def _assert_local_renderer(html: TextResourceContents, uri: str) -> None:
    assert str(html.uri) == uri and html.mime_type == UI_MIME_TYPE
    assert len(html.model_dump_json(by_alias=True).encode("utf-8")) < 1_048_576
    assert html.text.lstrip().lower().startswith("<!doctype html>")
    assert "<script" in html.text and "ui/initialize" in html.text and "tools/call" in html.text
    assert "maximum_bytes" in html.text and "sdk-upload" in html.text
    assert not re.search(r"<(?:script|link|iframe|img)\b[^>]*\s(?:src|href)\s*=", html.text, re.IGNORECASE)


def _file(data: bytes) -> dict[str, object]:
    return {
        "name": "visitor.pdf", "type": "application/pdf", "size": len(data),
        "data": base64.b64encode(data).decode("ascii"),
    }


_DOCUMENT = b"%PDF-kind-secret-upload-12345678"


@dataclass(frozen=True)
class Picker:
    submit: str
    ticket: str
    uri: str

    async def assert_rejected(self, client: Client[Any], data: bytes) -> None:
        result = await client.call_tool(
            self.submit, {"ticket": self.ticket, "file": _file(data)}, raise_on_error=False,
        )
        assert result.is_error and not result.structured_content
        assert _file(data)["data"] not in str(result.content)
        assert "kind-secret-upload" not in str(result.content)

    async def assert_stale(self, client: Client[Any]) -> None:
        await self.assert_rejected(client, _DOCUMENT)

    async def approve(self, client: Client[Any], greeting: str) -> None:
        arguments = {"ticket": self.ticket, "file": _file(_DOCUMENT)}
        pending = await client.session.call_tool(self.submit, arguments, allow_input_required=True, read_timeout_seconds=30)
        assert isinstance(pending, InputRequiredResult)
        assert _file(_DOCUMENT)["data"] not in repr(pending)
        approval = {"connector_approval": ElicitResult(action="accept", content={"value": True})}
        changed = {**arguments, "file": _file(_DOCUMENT[:-1] + b"9")}
        with pytest.raises(MCPError):
            await client.session.call_tool(
                self.submit, changed, request_state=pending.request_state, input_responses=approval, read_timeout_seconds=30,
            )
        result = await client.session.call_tool(
            self.submit, arguments, request_state=pending.request_state, input_responses=approval, read_timeout_seconds=30,
        )
        assert isinstance(result, CallToolResult) and not result.is_error
        assert result.structured_content == {"result": [greeting, "visitor.pdf", "application/pdf", 32, True]}

    async def assert_accepted(self, client: Client[Any], greeting: str) -> None:
        result = await client.call_tool(self.submit, {"ticket": self.ticket, "file": _file(_DOCUMENT)})
        assert result.structured_content == {"result": [greeting, "visitor.pdf", "application/pdf", 32, True]}


@dataclass(frozen=True)
class MixedAccess:
    client: Client[Any]
    identifier: str

    @property
    def greeting(self) -> str:
        return sdk_public_tool_name(UUID(self.identifier), "mixed_greeter", "greet")

    @property
    def inspect(self) -> str:
        return sdk_public_tool_name(UUID(self.identifier), "mixed_greeter", "inspect")

    @property
    def fixed(self) -> str:
        return f"umbod-managed://{self.identifier}/welcome/local"

    async def listing(self) -> tuple[bool, bool, bool, bool, bool]:
        tools = {item.name for item in await self.client.list_tools()}
        prompts = {item.name for item in await self.client.list_prompts()}
        resources = {str(item.uri) for item in await self.client.list_resources()}
        templates = {item.uri_template for item in await self.client.list_resource_templates()}
        return (
            self.greeting in tools, self.greeting in prompts, self.fixed in resources,
            self.fixed + "/{visitor}" in templates, self.inspect in tools,
        )

    async def wait_for_all(self) -> None:
        async with asyncio.timeout(15):
            while not all(await self.listing()):
                await asyncio.sleep(0.25)

    async def assert_tool(self, greeting: str) -> None:
        result = await self.client.call_tool(self.greeting, {})
        assert result.structured_content == {"result": greeting}

    async def assert_reads_denied(self) -> None:
        with pytest.raises(MCPError):
            await self.client.get_prompt(self.greeting, {"visitor": "Ada"})
        for uri in (self.fixed, self.fixed + "/Ada"):
            with pytest.raises(MCPError):
                await self.client.read_resource(uri)

    async def assert_withdrawn(self, submit: str, uri: str) -> None:
        await self.assert_reads_denied()
        for name in (self.greeting, self.inspect, submit):
            result = await self.client.call_tool(name, {}, raise_on_error=False)
            assert result.is_error and not result.structured_content
        with pytest.raises(MCPError):
            await self.client.read_resource(uri)
        assert not any(await self.listing())
        assert submit not in {tool.name for tool in await self.client.list_tools()}
        assert uri not in {str(resource.uri) for resource in await self.client.list_resources()}

    async def assert_reads(self, greeting: str, values: dict[str, object]) -> None:
        prompt = await self.client.get_prompt(self.greeting, {"visitor": "Ada"})
        message, = prompt.messages
        assert message.role == "user" and isinstance(message.content, TextContent)
        assert message.content.text == greeting + ", Ada"
        overview, = await self.client.read_resource(self.fixed)
        assert isinstance(overview, TextResourceContents)
        assert str(overview.uri) == self.fixed and overview.mime_type == "text/plain"
        assert overview.text == greeting
        uri = self.fixed + "/Ada"
        details, = await self.client.read_resource(uri)
        assert isinstance(details, TextResourceContents)
        assert str(details.uri) == uri and details.mime_type == "application/json"
        data = json.loads(details.text)
        assert data == {"visitor": "Ada", "message": greeting, "settings": values}
        assert data["settings"]["enabled"] is False
        assert type(data["settings"]["copies"]) is int

    async def open_picker(self) -> Picker:
        tools = {item.name: item for item in await self.client.list_tools()}
        picker = tools[self.inspect]
        assert picker.meta and picker.meta["ui"]["visibility"] == ["model"]
        uri = picker.meta["ui"]["resourceUri"]
        assert uri == f"ui://umbod-managed/{UUID(self.identifier).hex}/inspect/index.html"
        html, = await self.client.read_resource(uri)
        assert isinstance(html, TextResourceContents)
        _assert_local_renderer(html, uri)
        result = await self.client.call_tool(self.inspect, {})
        payload = result.structured_content
        assert payload is not None and set(payload) == {"submit", "ticket", "maximum_bytes"}
        assert type(payload["maximum_bytes"]) is int and payload["maximum_bytes"] == len(_DOCUMENT)
        assert re.fullmatch(r"sdk-upload\.[0-9a-f]{64}", payload["submit"])
        assert re.fullmatch(r"[0-9a-f]{64}", payload["ticket"])
        submit = tools[payload["submit"]]
        assert submit.meta and submit.meta["ui"]["visibility"] == ["app"]
        assert submit.output_schema == business_schema({})
        assert picker.output_schema is not None
        assert set(picker.output_schema["properties"]) == {"submit", "ticket", "maximum_bytes"}
        assert picker.output_schema["additionalProperties"] is False
        return Picker(submit.name, payload["ticket"], uri)

    async def exercise(self, version: str, values: dict[str, object]) -> Picker:
        greeting = f"Hello {version} {values['workspace']}"
        await self.wait_for_all()
        await self.assert_tool(greeting)
        await self.assert_reads(greeting, values)
        with pytest.raises(MCPError):
            await self.client.get_prompt(self.greeting, {"visitor": "Ada", "extra": "denied"})
        with pytest.raises(MCPError):
            await self.client.read_resource(self.fixed + "/Ada%2FBob")
        picker = await self.open_picker()
        denied = await self.client.call_tool(self.inspect, {"file": _file(_DOCUMENT)}, raise_on_error=False)
        assert denied.is_error and not denied.structured_content
        await picker.assert_rejected(self.client, _DOCUMENT + b"x")
        await picker.assert_accepted(self.client, greeting)
        return picker
