import pytest
from fastmcp.exceptions import ToolError
from fastmcp.server.providers import LocalProvider

from umbod.mcp.tools.internal import InternalToolProvider

from .conftest import DiagnosticMcp


@pytest.mark.asyncio
async def test_gateway_exposes_original_diagnostic_schema_only_when_configured(diagnostic_mcp: DiagnosticMcp) -> None:
    server = diagnostic_mcp.server
    original, = await server.local_provider.list_tools()
    provider = InternalToolProvider(server, LocalProvider(), lambda key: key in {"internal:agent-behaviour"})
    candidate, = await provider.eligible_search_candidates()
    assert candidate.tool_name == original.name == "report_diagnostic"
    assert candidate.input_schema == original.parameters
    assert candidate.connector_id == "internal:agent-behaviour"
    disabled = InternalToolProvider(server, LocalProvider(), lambda key: key in {"internal:filesystem"})
    assert not await disabled.configured_tool_name_claims()
    with pytest.raises(ToolError, match="not available"):
        await disabled.execute_tool(original.name, {})


@pytest.mark.asyncio
async def test_gateway_respects_disabled_diagnostic_reporting(default_diagnostic_mcp: DiagnosticMcp) -> None:
    provider = InternalToolProvider(
        default_diagnostic_mcp.server, LocalProvider(), lambda key: key in {"internal:agent-behaviour"},
    )
    assert await provider.configured_tool_name_claims() == ("report_diagnostic",)
    assert not await provider.eligible_search_candidates()
    assert not await provider.owns_tool("report_diagnostic")
    with pytest.raises(ToolError, match="not available"):
        await provider.execute_tool("report_diagnostic", {})
