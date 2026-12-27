from typing import Any

import pytest
from fastmcp import Client
from mcp.types import CallToolResult, InputRequiredResult
from mcp.types import ElicitResult as WireElicitResult

DOWNSTREAM = {"connector_kind": "downstream_mcp", "connector_id": "reports"}


DELETE = {"operation": "delete_connector", "connector": DOWNSTREAM}


KEY = "admin_delete_connector_approval"


APPROVE = WireElicitResult(action="accept", content={"value": True})


async def unexpected_prompt(*args: object) -> dict[str, bool]:
    pytest.fail("No approval request expected")


async def connector_present(client: Client[Any], connector: dict[str, str]) -> bool:
    result = await client.call_tool(
        "admin_discover", {"request": {"operation": "list_connectors"}}
    )
    return any(
        item["connector"] == connector
        for item in result.structured_content["result"]["result"]
    )


RECEIPT = {"connector": DOWNSTREAM, "deleted": True}


async def deletion_challenge(client: Client[Any]) -> str:
    pending = await client.session.call_tool(
        "admin_apply", {"request": DELETE}, allow_input_required=True
    )
    assert isinstance(pending, InputRequiredResult) and pending.request_state
    return pending.request_state


async def resume_deletion(client: Client[Any], state: str) -> CallToolResult:
    result = await client.session.call_tool(
        "admin_apply",
        {"request": DELETE},
        request_state=state,
        input_responses={KEY: APPROVE},
        allow_input_required=True,
    )
    assert isinstance(result, CallToolResult)
    return result
