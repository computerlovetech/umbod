import argparse
import asyncio
import json
import sys
from dataclasses import asdict, dataclass
from typing import Any

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport


@dataclass(frozen=True, order=True)
class ManagedTool:
    connector_id: str
    operation_name: str


@dataclass(frozen=True)
class RuntimeCheckResult:
    api_base_url: str
    mcp_url: str
    mcp_tool_names: list[str]
    expected: list[ManagedTool]
    unexpected: list[ManagedTool]
    missing: list[ManagedTool]

    @property
    def ok(self) -> bool:
        return not self.unexpected and not self.missing


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-base-url", default="http://localhost:18010")
    parser.add_argument("--mcp-url", default="http://localhost:8011/mcp")
    parser.add_argument("--bearer-token", required=True)
    parser.add_argument("--api-bearer-token")
    args = parser.parse_args()
    result = asyncio.run(check_runtime_state(
        args.api_base_url, args.mcp_url, args.bearer_token, args.api_bearer_token or args.bearer_token,
    ))
    sys.stdout.write(json.dumps(asdict(result), indent=2, sort_keys=True) + "\n")
    if not result.ok:
        sys.exit(1)


async def _search(client: Client[Any], tool: ManagedTool) -> set[ManagedTool]:
    response = await client.call_tool("search_tools", {
        "query": tool.operation_name, "connector_ids": [tool.connector_id], "limit": 50,
    })
    assert response.structured_content is not None
    return {
        ManagedTool(match["connector_id"], match["operation_name"])
        for match in response.structured_content["matches"]
    }


async def check_runtime_state(
    api_base_url: str, mcp_url: str, bearer_token: str, api_bearer_token: str,
) -> RuntimeCheckResult:
    async with httpx2.AsyncClient(
        base_url=api_base_url, headers={"Authorization": f"Bearer {api_bearer_token}"}, timeout=15,
    ) as api:
        catalogue = (await api.get("/api/me/connectors")).raise_for_status().json()
    expected = {
        ManagedTool(connector["connector_id"], capability["key"])
        for connector in catalogue["connectors"] if connector["kind"] == "sdk"
        for capability in connector["capabilities"] if capability["kind"] == "tool"
    }
    transport = StreamableHttpTransport(mcp_url, headers={"Authorization": f"Bearer {bearer_token}"})
    async with Client(transport) as client:
        tools = await client.list_tools()
        names = sorted(tool.name for tool in tools)
        actual = {
            ManagedTool(tool.meta["connector_id"], tool.meta["operation_name"])
            for tool in tools if tool.meta and tool.meta.get("connector_id", "").startswith("sdk:")
        }
        if "search_tools" in names:
            for missing in sorted(expected - actual):
                actual.update(await _search(client, missing))
    return RuntimeCheckResult(api_base_url, mcp_url, names, sorted(expected), sorted(actual - expected), sorted(expected - actual))


if __name__ == "__main__":
    main()
