import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AuthContext
from fastmcp.server.middleware import AuthMiddleware
from fastmcp.server.providers import LocalProvider
from fastmcp.server.transforms.visibility import Visibility
from fastmcp.tools import InputRequiredToolResult, ToolResult
from mcp.types import InputRequiredResult

from tests.support.signals import InMemorySignalFailureHandler
from umbod.core.tool_exposure import ProviderExposure
from umbod.mcp.connector_scope import reset_request_connector_scope, set_request_connector_scope
from umbod.mcp.filesystem import FILESYSTEM_TOOL_NAMES
from umbod.mcp.signals import McpInvocationPublisher, McpSignals, McpToolInvocationCompleted
from umbod.mcp.tools import McpObservedToolRegistrar
from umbod.mcp.tools.exposure import DirectToolExposure, ProviderRouting
from umbod.mcp.tools.internal import InternalToolProvider, internal_provider_key


@pytest.fixture
def completions() -> list[McpToolInvocationCompleted]:
    return []


@pytest.fixture
def publisher(completions: list[McpToolInvocationCompleted]) -> McpInvocationPublisher:
    signals = McpSignals(InMemorySignalFailureHandler())
    signals.invocation_completed.connect("capture", completions.append)
    return McpInvocationPublisher(signals)


async def _browse(path: str) -> ToolResult:
    return ToolResult(content=path)


def _allowed(_context: AuthContext) -> bool:
    return True


def test_internal_keys_are_exact_builtin_names() -> None:
    assert {internal_provider_key(name) for name in FILESYSTEM_TOOL_NAMES} == {"internal:filesystem"}
    assert internal_provider_key("report_diagnostic") == "internal:agent-behaviour"
    for name in ("filesystem_other", "admin_apply", "execute_tool", "search_tools", "execute_code", ""):
        assert internal_provider_key(name) == ""


@pytest.mark.asyncio
async def test_only_configured_observed_tools_from_their_trusted_source_are_claimed(
    publisher: McpInvocationPublisher, completions: list[McpToolInvocationCompleted],
) -> None:
    server = FastMCP()
    filesystem = LocalProvider()
    registrar = McpObservedToolRegistrar(filesystem, publisher)
    original = registrar.register(_browse, name="filesystem_browse", description="Browse", auth=_allowed)
    registrar.register(_browse, name="report_diagnostic", description="Wrong source", auth=_allowed)
    local = McpObservedToolRegistrar(server, publisher)
    for name in ("admin_apply", "execute_tool", "filesystem_upload"):
        local.register(_browse, name=name, description="Not eligible", auth=_allowed)
    provider = InternalToolProvider(server, filesystem, lambda key: key in {"internal:filesystem", "internal:admin", ""})

    assert await provider.configured_tool_name_claims() == (original.name,)
    candidate, = await provider.eligible_search_candidates()
    assert candidate.tool_name == candidate.operation_name == original.name
    assert candidate.connector_id == "internal:filesystem"
    assert candidate.input_schema == original.parameters
    assert candidate.description == original.description
    result = await provider.execute_tool(original.name, {"path": "home"})
    assert result.content[0].text == "home"
    assert [event.started.tool.tool_name for event in completions] == [original.name]
    for name in ("admin_apply", "execute_tool", "filesystem_upload", "report_diagnostic"):
        with pytest.raises(ToolError, match="not available"):
            await provider.execute_tool(name, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("denial", ["component", "global", "scope"])
async def test_execution_rechecks_caller_after_discovery(
    publisher: McpInvocationPublisher, completions: list[McpToolInvocationCompleted], denial: str,
) -> None:
    allowed = True

    async def authorize(context: AuthContext) -> bool:
        return allowed and context.component.name == "filesystem_browse"

    server = FastMCP()
    if denial == "global":
        server.add_middleware(AuthMiddleware(auth=authorize))
    filesystem = LocalProvider()
    McpObservedToolRegistrar(filesystem, publisher).register(
        _browse, name="filesystem_browse", description="Browse", auth=authorize if denial == "component" else _allowed,
    )
    provider = InternalToolProvider(server, filesystem, lambda key: key in {"internal:filesystem"})
    assert await provider.owns_tool("filesystem_browse")
    allowed = False
    token = set_request_connector_scope("mail" if denial == "scope" else "")
    try:
        assert not await provider.eligible_search_candidates()
        assert not await provider.owns_tool("filesystem_browse")
        with pytest.raises(ToolError, match="not available"):
            await provider.execute_tool("filesystem_browse", {"path": "home"})
        assert not completions
    finally:
        reset_request_connector_scope(token)


@pytest.mark.asyncio
async def test_gateway_skips_only_direct_routing_not_server_visibility(publisher: McpInvocationPublisher) -> None:
    server = FastMCP()
    filesystem = LocalProvider()
    McpObservedToolRegistrar(filesystem, publisher).register(
        _browse, name="filesystem_browse", description="Browse", auth=_allowed,
    )
    server.add_provider(filesystem)
    routing = ProviderRouting(server, {"internal:filesystem": ProviderExposure(mode="deferred")})
    server.add_transform(DirectToolExposure(routing, {}))
    provider = InternalToolProvider(server, filesystem, lambda key: key in {"internal:filesystem"})
    assert not await server.list_tools()
    assert await provider.owns_tool("filesystem_browse")
    server.add_transform(Visibility(False, names={"filesystem_browse"}))
    assert not await provider.eligible_search_candidates()
    with pytest.raises(ToolError, match="not available"):
        await provider.execute_tool("filesystem_browse", {"path": "home"})


@pytest.mark.asyncio
async def test_approval_challenge_is_returned_without_recording_completion(
    publisher: McpInvocationPublisher, completions: list[McpToolInvocationCompleted],
) -> None:
    pending = InputRequiredToolResult(InputRequiredResult(request_state="pending"))

    async def request_approval() -> ToolResult:
        return pending

    filesystem = LocalProvider()
    McpObservedToolRegistrar(filesystem, publisher).register(
        request_approval, name="filesystem_delete_file", description="Delete", auth=_allowed,
    )
    provider = InternalToolProvider(FastMCP(), filesystem, lambda key: key in {"internal:filesystem"})
    assert await provider.execute_tool("filesystem_delete_file", {}) is pending
    assert not completions
