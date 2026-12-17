import pytest
from fastmcp import Client

from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import application, application_settings, telemetry as telemetry, transport


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["filesystem", "agent-behaviour"])
async def test_admin_can_change_only_builtin_exposure(
    telemetry: McpTelemetryDependencies, provider: str,
) -> None:
    settings = application_settings()
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        read = {"request": {"operation": "read_internal_tool_exposure", "provider": provider}}
        before = await client.call_tool("admin_inspect", read)
        direct = {"mode": "direct", "groups": {}}
        assert before.structured_content["result"]["result"] == {"revision": 0, "policy": direct}
        policy = {"mode": "code_mode", "groups": {}}
        update = {
            "operation": "update_internal_tool_exposure", "provider": provider,
            "expected_revision": 0, "policy": policy,
        }
        forbidden = await client.call_tool(
            "admin_apply", {"request": {**update, "provider": "administrator"}}, raise_on_error=False,
        )
        assert forbidden.is_error
        changed = await client.call_tool("admin_apply", {"request": update})
        assert changed.structured_content["result"]["result"] == {"revision": 1, "policy": policy}
        stale = await client.call_tool("admin_apply", {"request": update}, raise_on_error=False)
        assert stale.is_error
        assert "read_internal_tool_exposure" in repr(stale)
        after = await client.call_tool("admin_inspect", read)
        assert after.structured_content["result"]["result"] == changed.structured_content["result"]["result"]
