import json
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from umbod.core.connectors.downstream_mcp.adapters.tool_mapping import map_sdk_tool
from umbod.infrastructure.mcp_client.client import FastMcpClient


@pytest.mark.asyncio
async def test_downstream_tool_listing_preserves_boolean_hints_without_coercing_malformed_hints() -> None:
    hints = {"boolean_true": True, "boolean_false": False, "string_true": "true", "integer_true": 1}

    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(405)
        body = json.loads(request.content)
        if body["method"] == "initialize":
            result = {
                "protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"},
            }
        elif body["method"] == "tools/list":
            result = {"tools": [
                {"name": name, "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": hint}}
                for name, hint in hints.items()
            ]}
        else:
            assert body["method"] == "notifications/initialized"
            return httpx2.Response(202)
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    def http_client(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(reply), **options)

    transport = StreamableHttpTransport("https://fixture.example.test/mcp", httpx_client_factory=http_client)
    async with FastMcpClient(Client(transport, mode="legacy")) as client:
        tools = tuple(map_sdk_tool(tool) for tool in await client.list_tools())

    assert {tool.name: tool.annotations for tool in tools} == {
        "boolean_true": {"readOnlyHint": True},
        "boolean_false": {"readOnlyHint": False},
        "string_true": {},
        "integer_true": {},
    }
