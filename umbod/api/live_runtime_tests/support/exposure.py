import asyncio
from typing import Any, Literal

import httpx2
from fastmcp import Client

from live_runtime_tests.support.mcp import checked


Exposure = Literal["direct", "deferred", "code_mode"]


async def visible_search_matches(client: Client[Any], **query: object) -> list[dict[str, Any]]:
    response = await client.call_tool("search_tools", query, raise_on_error=False)
    if response.is_error:
        assert response.content[0].text == "Authorization failed for tool 'search_tools': not found or not authorized"
        assert not response.structured_content
        return []
    assert response.structured_content is not None
    return response.structured_content["matches"]


def _policy(exposure: Exposure, granting_groups: tuple[str, ...]) -> dict[str, object]:
    groups = {} if exposure == "direct" else {group: {"mode": exposure} for group in granting_groups}
    return {"mode": "direct", "groups": groups}


async def _wait_for_listing(client: Client[Any], name: str, exposure: Exposure) -> None:
    executor = "execute_code" if exposure == "code_mode" else "execute_tool"
    async with asyncio.timeout(15):
        while True:
            listed = {tool.name for tool in await client.list_tools()}
            if exposure == "direct" and name in listed:
                return
            if exposure != "direct" and name not in listed and {"search_tools", executor} <= listed:
                return
            await asyncio.sleep(0.25)


async def change_exposure(
    admin: httpx2.Client, kind: Literal["portable", "downstream_mcp"], connector_id: str,
    granting_groups: tuple[str, ...], previous: Exposure, target: Exposure, *workers: tuple[Client[Any], str],
) -> None:
    url = f"/api/admin/connectors/{kind}/{connector_id}/capabilities?include=exposure"
    current = checked(admin.get(url))["exposure"]
    assert current == {"revision": 0 if previous == "direct" else 1, "policy": _policy(previous, granting_groups)}
    await asyncio.gather(*(_wait_for_listing(client, name, previous) for client, name in workers))
    if previous == target:
        return
    policy = _policy(target, granting_groups)
    updated = checked(admin.patch(url, json={"operations": [{
        "operation": "set_tool_exposure", "expected_revision": current["revision"], "policy": policy,
    }]}))["exposure"]
    assert updated == {"revision": current["revision"] + 1, "policy": policy}
    assert checked(admin.get(url))["exposure"] == updated
    await asyncio.gather(*(_wait_for_listing(client, name, target) for client, name in workers))
