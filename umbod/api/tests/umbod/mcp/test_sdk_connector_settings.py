import pytest
from fastmcp import Client

from tests.mcp_fixtures import build_test_mcp
from umbod.core.system_settings import (
    UpdateSdkConnectorSettings,
    create_system_settings_service,
)
from umbod.mcp.settings import MCPAppSettings, MCPSettings


@pytest.mark.asyncio
async def test_enabling_sdk_connectors_does_not_change_public_tool_discovery() -> None:
    server = await build_test_mcp(
        MCPAppSettings(mcp=MCPSettings(tool_exposure_default_mode="code_mode")),
    )
    runtime = server.persistence_runtime
    try:
        async with Client(server) as client:
            disabled_tools = await client.list_tools()
        await create_system_settings_service(
            runtime.database
        ).set_sdk_connectors_enabled(
            "administrator",
            UpdateSdkConnectorSettings(sdk_connectors_enabled=True),
        )
        async with Client(server) as client:
            enabled_tools = await client.list_tools()

        assert "execute_code" in {tool.name for tool in disabled_tools}
        assert enabled_tools == disabled_tools
    finally:
        await runtime.shutdown()
