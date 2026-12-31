import asyncio
from typing import Any, Literal

import httpx2
from fastmcp import Client

from live_runtime_tests.support.group_target import GroupTarget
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
    admin: httpx2.Client, kind: Literal["sdk", "downstream_mcp"], connector_id: str,
    granting_groups: tuple[GroupTarget, ...], previous: Exposure, target: Exposure, *workers: tuple[Client[Any], str],
) -> None:
    url = f"/api/admin/connectors/{kind}/{connector_id}/capabilities?include=exposure"
    permission_id = f"sdk:{connector_id}" if kind == "sdk" else connector_id
    current = checked(admin.get(url))["exposure"]
    overrides = dict(current["policy"]["groups"])
    assert current["policy"]["mode"] == "direct"
    for group in granting_groups:
        assert overrides.get(group.group_id) == (None if previous == "direct" else {"mode": previous})
    await asyncio.gather(*(_wait_for_listing(client, name, previous) for client, name in workers))
    if previous == target:
        return
    for group in granting_groups:
        group.patch_connectors(admin, {"exposures": [{
            "connector_id": permission_id, "expected_revision": current["revision"],
            "mode": "inherit" if target == "direct" else target,
        }]})
        if target == "direct":
            del overrides[group.group_id]
        else:
            overrides[group.group_id] = {"mode": target}
        updated = checked(admin.get(url))["exposure"]
        assert updated == {"revision": current["revision"] + 1, "policy": {"mode": "direct", "groups": overrides}}
        current = updated
    await asyncio.gather(*(_wait_for_listing(client, name, target) for client, name in workers))
