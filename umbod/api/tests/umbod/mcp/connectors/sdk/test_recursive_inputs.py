from typing import Literal

import mcp.types as mt
import pytest

from tests.support.sdk_inputs import invalid_tasks, task_arguments, task_schema
from tests.support import sdk_provider as provider


pytestmark = pytest.mark.asyncio
_OPERATION = "read-item"


@pytest.mark.parametrize("exposure", ["direct", "deferred", "codemode"])
async def test_client_receives_and_invokes_the_intact_task_graph(
    monkeypatch: pytest.MonkeyPatch, exposure: provider.Exposure,
) -> None:
    async with provider.session(monkeypatch, "all_tools", exposure=exposure, inventory="tasks") as session:
        name = session.public_name(_OPERATION)
        if exposure == "direct":
            tool = next(item for item in await session.client.list_tools() if item.name == name)
            assert tool.input_schema == task_schema()
        else:
            result = await session.client.call_tool("search_tools", {"query": "read item", "connector_ids": [session.permission_id]})
            assert result.structured_content is not None
            match = next(item for item in result.structured_content["matches"] if item["tool_name"] == name)
            assert match["input_schema"] == task_schema()
        valid = task_arguments()
        expected = {"result": {"operation": _OPERATION, "arguments": valid}}
        if exposure == "codemode":
            alias = session.code_name(_OPERATION)
            rejected = await session.execute_code(f"{alias}(**{invalid_tasks()[0]!r})")
            assert rejected["outcome"] == "failure"
            assert not session.guest.invocations
            accepted = await session.execute_code(f"{alias}(**{valid!r})")
            assert accepted["final_value"] == expected
        else:
            route, arguments = provider.tool_call(session, exposure, _OPERATION, valid)
            result = await session.client.call_tool(route, arguments)
            assert result.structured_content == expected
        assert session.guest.invocations == [_OPERATION]


@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_invalid_descendants_and_excessive_depth_never_reach_approval(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    async with provider.session(monkeypatch, "all_tools", exposure=exposure, inventory="tasks") as session:
        await provider.set_policy(session, _OPERATION, "ask", 0)
        deep = task_arguments()
        for _ in range(16):
            deep["root"] = {"name": "branch", "children": [deep["root"]]}
        for invalid in (*invalid_tasks(), deep):
            name, arguments = provider.tool_call(session, exposure, _OPERATION, invalid)
            result = await session.client.session.call_tool(name, arguments, allow_input_required=True)
            assert isinstance(result, mt.CallToolResult) and result.is_error
        assert not session.guest.prepared_sources
        assert not session.guest.invocations
