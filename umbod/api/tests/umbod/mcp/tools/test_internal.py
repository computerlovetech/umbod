import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AuthContext
from fastmcp.server.middleware import AuthMiddleware
from fastmcp.server.providers import LocalProvider
from fastmcp.server.transforms.visibility import Visibility
from fastmcp.tools import InputRequiredToolResult, ToolResult
from mcp.types import InputRequiredResult

from tests.support.signals import InMemorySignalFailureHandler
from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.core.tool_exposure import BuiltinProvider, Exposure, ProviderExposure
from umbod.mcp.connector_scope import reset_request_connector_scope, set_request_connector_scope
from umbod.mcp.signals import McpInvocationPublisher, McpSignals, McpToolInvocationCompleted
from umbod.mcp.tools import McpObservedToolRegistrar
from umbod.mcp.tools.exposure import DirectToolExposure, ProviderRouting
from umbod.mcp.tools.gateway.composition import install_tool_exposure
from umbod.mcp.public_tools import diagnostics_provider, filesystem_provider
from umbod.mcp.tools.gateway.authorization import ManagedConnectorTools, UnrestrictedConnectorTools


@pytest.fixture
def completions() -> list[McpToolInvocationCompleted]:
    return []


@pytest.fixture
def publisher(completions: list[McpToolInvocationCompleted]) -> McpInvocationPublisher:
    signals = McpSignals(InMemorySignalFailureHandler())
    signals.invocation_completed.connect("capture", completions.append)
    return McpInvocationPublisher(signals)


def test_managed_uploads_stay_direct_across_exposure_updates_until_withdrawn(
    publisher: McpInvocationPublisher,
) -> None:
    runtime = install_tool_exposure(FastMCP(), publisher, {}, timeout_seconds=5, connector_mode="deferred")
    runtime.routing.replace_managed_direct(frozenset({"sdk:files"}))
    assert runtime.routing.resolve("sdk:files", "upload").mode == "direct"
    assert runtime.routing.resolve("new-downstream", "read").mode == "deferred"
    runtime.replace_exposure({
        "connector:sdk:files": ProviderExposure(mode="deferred", groups={"members": Exposure(mode="code_mode")}),
    })
    assert not runtime.routing.searchable("connector:sdk:files")
    assert runtime.routing.resolve("sdk:files", "other").mode == "direct"
    assert runtime.routing.resolve("sdk:new", "read").mode == "deferred"
    assert runtime.routing.gateways == {"search_tools", "execute_tool"}
    runtime.routing.replace_managed_direct(frozenset())
    assert runtime.routing.searchable("connector:sdk:files")


async def _browse(path: str) -> ToolResult:
    return ToolResult(content=path)


def _allowed(_context: AuthContext) -> bool:
    return True


@pytest.mark.asyncio
async def test_gateway_routes_and_refreshes_without_connector_registration(publisher: McpInvocationPublisher) -> None:
    server = FastMCP()
    filesystem = LocalProvider()
    McpObservedToolRegistrar(filesystem, publisher).for_provider(BuiltinProvider.FILESYSTEM).register(
        _browse, name="browse", description="Browse folders", auth=_allowed,
    )
    server.add_provider(filesystem)
    runtime = install_tool_exposure(
        server, publisher, {"internal:filesystem": ProviderExposure(mode="deferred")},
        timeout_seconds=5, connector_mode="direct",
    )
    runtime.add_gateway_provider(filesystem_provider(server, filesystem, runtime.routing.searchable))

    async with Client(server) as client:
        assert {tool.name for tool in await client.list_tools()} == {"search_tools", "execute_tool"}
        matches = await client.call_tool("search_tools", {"query": "browse"})
        assert "browse" in matches.content[0].text
        result = await client.call_tool("execute_tool", {"tool_name": "browse", "arguments": {"path": "home"}})
        assert result.content[0].text == "home"
        runtime.replace_exposure({"internal:filesystem": ProviderExposure(mode="code_mode")})
        assert {tool.name for tool in await client.list_tools()} == {"search_tools", "execute_code"}
        code = await client.call_tool("execute_code", {"code": "browse(path='archive')"})
        assert code.structured_content["outcome"] == "success"
        assert code.structured_content["nested_calls"][0]["tool_name"] == "browse"
        runtime.replace_exposure({})
        assert [tool.name for tool in await client.list_tools()] == ["browse"]


@pytest.mark.asyncio
async def test_independent_providers_only_claim_and_execute_their_own_tools(publisher: McpInvocationPublisher) -> None:
    server = FastMCP()
    registrar = McpObservedToolRegistrar(server, publisher)
    registrar.for_provider(BuiltinProvider.FILESYSTEM).register(
        _browse, name="browse", description="Browse folders", auth=_allowed,
    )
    registrar.for_provider(BuiltinProvider.AGENT_BEHAVIOUR).register(
        _browse, name="diagnose", description="Inspect behaviour", auth=_allowed,
    )
    diagnostics_policy = {"internal:agent-behaviour": ProviderExposure(mode="code_mode")}
    runtime = install_tool_exposure(
        server, publisher, {**diagnostics_policy, "internal:filesystem": ProviderExposure(mode="deferred")}, timeout_seconds=5, connector_mode="direct",
    )
    filesystem = filesystem_provider(server, server.local_provider, runtime.routing.searchable)
    diagnostics = diagnostics_provider(server, runtime.routing.searchable)
    runtime.add_gateway_provider(filesystem)
    runtime.add_gateway_provider(diagnostics)
    assert await filesystem.configured_tool_name_claims() == ("browse",)
    assert await diagnostics.configured_tool_name_claims() == ("diagnose",)
    with pytest.raises(ToolError, match="not available"):
        await filesystem.execute_tool("diagnose", {"path": "private"})
    with pytest.raises(ToolError, match="not available"):
        await diagnostics.execute_tool("browse", {"path": "private"})

    scope = UnrestrictedConnectorTools()
    deferred, = await runtime.gateway_candidates(scope, route="execute_tool")
    assert deferred.tool_name == "browse"
    code, = await runtime.gateway_candidates(scope, route="execute_code")
    assert code.tool_name == "diagnose"
    runtime.replace_exposure(diagnostics_policy)
    assert not await filesystem.configured_tool_name_claims()
    assert not await runtime.gateway_candidates(scope, route="execute_tool")
    assert await runtime.gateway_candidates(scope, route="execute_code") == [code]
    assert await diagnostics.owns_tool("diagnose")


@pytest.mark.asyncio
async def test_managed_gateway_trusts_only_the_mounted_filesystem_not_matching_owner_or_grants(
    publisher: McpInvocationPublisher,
) -> None:
    server = FastMCP()
    policy = ProviderExposure(mode="deferred")
    runtime = install_tool_exposure(
        server, publisher, {"internal:filesystem": policy, "internal:agent-behaviour": policy},
        timeout_seconds=5, connector_mode="direct",
    )
    trusted, lookalike = LocalProvider(), LocalProvider()
    for source, name in ((trusted, "filesystem_browse"), (lookalike, "filesystem_share")):
        McpObservedToolRegistrar(source, publisher).for_provider(BuiltinProvider.FILESYSTEM).register(
            _browse, name=name, description="Browse folders", auth=_allowed,
        )
    McpObservedToolRegistrar(server, publisher).for_provider(BuiltinProvider.AGENT_BEHAVIOUR).register(
        _browse, name="diagnose", description="Inspect behaviour", auth=_allowed,
    )
    runtime.mount_filesystem(filesystem_provider(server, trusted, runtime.routing.searchable))
    runtime.add_gateway_provider(filesystem_provider(server, lookalike, runtime.routing.searchable))
    runtime.add_gateway_provider(diagnostics_provider(server, runtime.routing.searchable))

    scope = ManagedConnectorTools(frozenset({
        ConnectorToolRef("internal:filesystem", "filesystem_share"),
        ConnectorToolRef("internal:agent-behaviour", "diagnose"),
    }))
    candidates = await runtime.gateway_candidates(scope, route="search")
    assert [candidate.tool_name for candidate in candidates] == ["filesystem_browse"]
    result = await runtime.execute_tool("filesystem_browse", {"path": "allowed"}, ManagedConnectorTools(frozenset()))
    assert result.content[0].text == "allowed"
    for name in ("filesystem_share", "diagnose"):
        with pytest.raises(ToolError, match="Unknown tool or tool not available"):
            await runtime.execute_tool(name, {"path": "private"}, scope)


@pytest.mark.asyncio
async def test_direct_visibility_follows_registration_not_tool_name(publisher: McpInvocationPublisher) -> None:
    server = FastMCP()
    registrar = McpObservedToolRegistrar(server, publisher)
    registrar.for_provider(BuiltinProvider.FILESYSTEM).register(
        _browse, name="renamed_browse", description="Browse", auth=_allowed,
    )
    registrar.register(_browse, name="filesystem_browse", description="Infrastructure", auth=_allowed)
    routing = ProviderRouting(server, {"internal:filesystem": ProviderExposure(mode="deferred")}, connector_mode="direct")
    server.add_transform(DirectToolExposure(routing))
    assert [tool.name for tool in await server.list_tools()] == ["filesystem_browse"]


@pytest.mark.asyncio
async def test_only_configured_observed_tools_from_their_trusted_source_are_claimed(
    publisher: McpInvocationPublisher, completions: list[McpToolInvocationCompleted],
) -> None:
    server = FastMCP()
    filesystem = LocalProvider()
    registrar = McpObservedToolRegistrar(filesystem, publisher).for_provider(BuiltinProvider.FILESYSTEM)
    original = registrar.register(_browse, name="filesystem_browse", description="Browse", auth=_allowed)
    registrar.for_provider(BuiltinProvider.AGENT_BEHAVIOUR).register(
        _browse, name="report_diagnostic", description="Wrong source", auth=_allowed,
    )
    local = McpObservedToolRegistrar(server, publisher)
    for name in ("admin_apply", "execute_tool", "filesystem_upload"):
        local.register(_browse, name=name, description="Not eligible", auth=_allowed)
    provider = filesystem_provider(server, filesystem, lambda key: key in {"internal:filesystem", "internal:admin", ""})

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
    McpObservedToolRegistrar(filesystem, publisher).for_provider(BuiltinProvider.FILESYSTEM).register(
        _browse, name="filesystem_browse", description="Browse", auth=authorize if denial == "component" else _allowed,
    )
    provider = filesystem_provider(server, filesystem, lambda key: key in {"internal:filesystem"})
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
    McpObservedToolRegistrar(filesystem, publisher).for_provider(BuiltinProvider.FILESYSTEM).register(
        _browse, name="filesystem_browse", description="Browse", auth=_allowed,
    )
    server.add_provider(filesystem)
    routing = ProviderRouting(server, {"internal:filesystem": ProviderExposure(mode="deferred")}, connector_mode="direct")
    server.add_transform(DirectToolExposure(routing))
    provider = filesystem_provider(server, filesystem, lambda key: key in {"internal:filesystem"})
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
    McpObservedToolRegistrar(filesystem, publisher).for_provider(BuiltinProvider.FILESYSTEM).register(
        request_approval, name="filesystem_delete_file", description="Delete", auth=_allowed,
    )
    provider = filesystem_provider(FastMCP(), filesystem, lambda key: key in {"internal:filesystem"})
    assert await provider.execute_tool("filesystem_delete_file", {}) is pending
    assert not completions
