import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal, cast

import pytest
from fastmcp.tools import ToolResult
from mcp.types import TextContent

from umbod.mcp.tools.gateway import sandbox
from umbod.mcp.tools.gateway.search import ConnectorToolSearchCandidate
from umbod.mcp.tools.gateway.authorization import (
    ConnectorToolAuthorizationScope,
    UnrestrictedConnectorTools,
)
from umbod.mcp.connectors.recovery import ConnectorToolRecoveryResult
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime


ExternalFunctions = dict[str, Callable[..., Awaitable[Any]]]
FakeRuntime = Callable[[ExternalFunctions], Awaitable[object]]
ConnectorOperation = Callable[[], Awaitable[ToolResult]]


class FakeRegistry:
    def __init__(self, operation: ConnectorOperation) -> None:
        self._operation = operation

    async def gateway_candidates(
        self, authorization_scope: ConnectorToolAuthorizationScope, *, route: str
    ) -> list[ConnectorToolSearchCandidate]:
        return [
            ConnectorToolSearchCandidate(
                tool_name="fake_tool",
                description="Fake tool",
                connector_id="fake",
                operation_name="test",
                input_schema={},
            )
        ]

    async def execute_gateway_tool(
        self, tool_name: str, arguments: Mapping[str, Any], authorization_scope: ConnectorToolAuthorizationScope, *, route: str
    ) -> ToolResult:
        return await self._operation()


@pytest.fixture
def make_adapter(monkeypatch: pytest.MonkeyPatch) -> Callable[[FakeRuntime], sandbox.FastMcpMontyCodeModeAdapter]:
    def make(runtime: FakeRuntime) -> sandbox.FastMcpMontyCodeModeAdapter:
        async def run(
            provider: sandbox.MontySandboxProvider, code: str, *, external_functions: ExternalFunctions
        ) -> object:
            return await runtime(external_functions)

        monkeypatch.setattr(sandbox.MontySandboxProvider, "run", run)
        return sandbox.FastMcpMontyCodeModeAdapter(5.0)

    return make


async def _successful_connector() -> ToolResult:
    return ToolResult(structured_content={"completed": True})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure_kind", "reported_error"),
    [("raised", "connector_execution_failed"), ("recovery", "Reconnect the test connector.")],
)
async def test_connector_failure_is_sanitized_and_recorded_once(
    make_adapter: Callable[[FakeRuntime], sandbox.FastMcpMontyCodeModeAdapter],
    failure_kind: Literal["raised", "recovery"],
    reported_error: str,
) -> None:
    async def execute() -> ToolResult:
        if failure_kind == "raised":
            raise ValueError("private connector diagnostics")
        return ConnectorToolRecoveryResult(
            content=[TextContent(type="text", text="Reconnect the test connector.")]
        )

    bridge_errors: list[RuntimeError] = []

    async def run(functions: ExternalFunctions) -> object:
        try:
            return await functions["fake_tool"](value="private argument")
        except RuntimeError as error:
            bridge_errors.append(error)
            raise

    result = await make_adapter(run).execute(
        "42", cast(ToolExposureRuntime, FakeRegistry(execute)),
        UnrestrictedConnectorTools(),
    )

    assert [str(error) for error in bridge_errors] == ["connector_execution_failed"]
    assert bridge_errors[0].__context__ is None
    assert result == sandbox.FailedCodeExecution(
        printed_output="", error="Code execution failed.",
        nested_calls=[sandbox.FailedNestedConnectorCall(tool_name="fake_tool", arguments={}, error=reported_error)],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "outcome_type", "message"),
    [
        (ValueError, sandbox.FailedCodeExecution, "Code execution failed."),
        (TimeoutError, sandbox.TimedOutCodeExecution, "Code execution timed out."),
    ],
)
async def test_sandbox_runtime_failure_preserves_completed_calls_and_printed_output(
    make_adapter: Callable[[FakeRuntime], sandbox.FastMcpMontyCodeModeAdapter],
    error_type: type[Exception],
    outcome_type: type[sandbox.FailedCodeExecution | sandbox.TimedOutCodeExecution],
    message: str,
) -> None:
    async def run(functions: ExternalFunctions) -> object:
        await functions["fake_tool"]()
        await functions["_codemode_print"]("completed")
        raise error_type("private runtime diagnostics")

    result = await make_adapter(run).execute(
        "42", cast(ToolExposureRuntime, FakeRegistry(_successful_connector)),
        UnrestrictedConnectorTools(),
    )

    assert result == outcome_type(
        printed_output="completed\n", error=message,
        nested_calls=[
            sandbox.SuccessfulNestedConnectorCall(tool_name="fake_tool", arguments={}, result={"completed": True})
        ],
    )


@pytest.mark.asyncio
async def test_timeout_during_write_warns_against_replay_without_exposing_arguments() -> None:
    sends = 0

    async def write() -> ToolResult:
        nonlocal sends
        sends += 1
        await asyncio.Event().wait()
        raise AssertionError("Unexpected completion")

    result = await sandbox.FastMcpMontyCodeModeAdapter(0.25).execute(
        'fake_tool(value="private argument")', cast(ToolExposureRuntime, FakeRegistry(write)),
        UnrestrictedConnectorTools(),
    )

    assert sends == 1
    assert isinstance(result, sandbox.TimedOutCodeExecution)
    assert "Operation state: unknown" in result.error
    assert "inspect_before_retry" in result.error
    assert "Do not retry automatically" in result.error
    assert not result.nested_calls
    assert "private argument" not in result.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["connector", "runtime"])
async def test_caller_cancellation_propagates_through_sandbox_boundaries(
    make_adapter: Callable[[FakeRuntime], sandbox.FastMcpMontyCodeModeAdapter],
    boundary: Literal["connector", "runtime"],
) -> None:
    entered = asyncio.Event()
    blocked = asyncio.Event()

    async def wait_for_cancellation() -> None:
        entered.set()
        await blocked.wait()

    async def connector() -> ToolResult:
        await wait_for_cancellation()
        return await _successful_connector()

    async def run(functions: ExternalFunctions) -> object:
        if boundary == "connector":
            return await functions["fake_tool"]()
        return await wait_for_cancellation()

    async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
        task = tasks.create_task(make_adapter(run).execute(
            "42", cast(ToolExposureRuntime, FakeRegistry(connector)),
            UnrestrictedConnectorTools(),
        ))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
