import asyncio
from dataclasses import dataclass
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from fastmcp import FastMCP
from fastmcp.tools import Tool

from tests.support.public_tools import register_public_connector_tools
from tests.support.tool_exposure import provider_exposure
from tests.support.native_tool_states import native_tool_options
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from tests.support.signals import InMemorySignalFailureHandler
from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.core.connectors.native.runtime.tools import ConcreteConnectorToolMapping
from umbod.core.connectors.native.tools.runtime_state import ConnectorToolRuntimeState
from umbod.core.invocation.failure_evidence import InvocationFailureOrigin, InvocationRejectedFailure
from umbod.core.invocation.policy import PermitAllConnectorInvocationPolicy
from umbod.core.publishing import ConnectorPublishingStore
from umbod.mcp.connectors.native.tools import (
    InMemoryConnectorToolRuntimeStateStore,
    registration,
)
from umbod.mcp.tools.gateway.authorization import UnrestrictedConnectorTools
from umbod.mcp.signals import McpSignals
from umbod.mcp.signals.events import (
    McpToolInvocationCompleted,
    McpToolInvocationFailed,
    McpToolInvocationFailureCategory,
)
from umbod.mcp.signals.execution import SignalToolExecutionPipelineFactory
from umbod.proxies import Model


@dataclass(frozen=True)
class RegisteredTool:
    tool: Tool
    authorization_scope: Mock
    is_published: AsyncMock
    invocations: list[bool]
    completions: list[McpToolInvocationCompleted]


@pytest_asyncio.fixture
async def registered_tool(monkeypatch: pytest.MonkeyPatch) -> RegisteredTool:
    authorization_scope = Mock(return_value=UnrestrictedConnectorTools())
    monkeypatch.setattr(registration, "get_allowed_connector_tool_refs", authorization_scope)
    configuration = InMemoryConnectorCurrentConfigurationStore()
    await configuration.save_current_configuration("native", Model())
    publication = AsyncMock(spec=ConnectorPublishingStore)
    publication.is_published.return_value = True
    states = InMemoryConnectorToolRuntimeStateStore()
    states.save_runtime_state(ConnectorToolRuntimeState(
        key=ConnectorToolRef("native", "read"), status="enabled",
    ))
    invocations: list[bool] = []
    completions: list[McpToolInvocationCompleted] = []
    signals = McpSignals(InMemorySignalFailureHandler())
    signals.invocation_completed.connect("capture", completions.append)

    def operation() -> dict[str, bool]:
        invocations.append(True)
        return {"executed": True}

    server = FastMCP("native-admission")
    await register_public_connector_tools(
        server,
        connector_code_execution_timeout_seconds=30.0,
        provider_exposure=provider_exposure("direct", "native"),
        connector_registrations=[{
            "id": "native", "capability_description": "Read data", "configuration_schema": Model,
        }],
        connector_configuration_store=configuration,
        connector_publishing_store=publication,
        **native_tool_options(states),
        connector_tool_mappings=[ConcreteConnectorToolMapping("native", "read", "Read", operation, {})],
        signals=signals,
        execution_pipelines=SignalToolExecutionPipelineFactory(signals, PermitAllConnectorInvocationPolicy()),
    )
    tool = await server.get_tool("native_read")
    publication.is_published.reset_mock()
    return RegisteredTool(tool, authorization_scope, publication.is_published, invocations, completions)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_source", ["scope", "availability"])
async def test_native_admission_check_failure_is_a_sanitized_denial(
    registered_tool: RegisteredTool, failure_source: str,
) -> None:
    if failure_source == "scope":
        registered_tool.authorization_scope.side_effect = ValueError("private scope detail")
    else:
        registered_tool.is_published.side_effect = OSError("private availability detail")

    result = (await registered_tool.tool.run({})).to_mcp_result()

    assert result.is_error is True
    assert "Connector invocation denied" in str(result)
    assert "private" not in str(result)
    assert registered_tool.invocations == []
    if failure_source == "scope":
        registered_tool.is_published.assert_not_awaited()
    else:
        registered_tool.is_published.assert_awaited_once_with("native")
    (completion,) = registered_tool.completions
    assert isinstance(completion, McpToolInvocationFailed)
    assert completion.failure_category is McpToolInvocationFailureCategory.AUTHORIZATION
    assert completion.evidence == InvocationRejectedFailure(InvocationFailureOrigin.CLIENT_INPUT)


@pytest.mark.asyncio
async def test_native_admission_propagates_cancellation_while_checking_availability(
    registered_tool: RegisteredTool,
) -> None:
    entered = asyncio.Event()
    released = asyncio.Event()

    async def wait_for_publication(connector_id: str) -> bool:
        entered.set()
        await released.wait()
        return True

    registered_tool.is_published.side_effect = wait_for_publication
    invocation = asyncio.create_task(registered_tool.tool.run({}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        invocation.cancel()
        done, _ = await asyncio.wait((invocation,), timeout=5)
        assert invocation in done
        assert invocation.cancelled()
    finally:
        released.set()
        await asyncio.gather(invocation, return_exceptions=True)
    assert registered_tool.invocations == []
    assert registered_tool.completions == []
