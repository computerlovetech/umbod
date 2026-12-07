import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal, cast

import pytest
from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import JsonValue

from umbod.mcp.connectors.native.tools.deployment_modes.codemode import sandbox
from umbod.mcp.connectors.native.tools.discovery.search import ConnectorToolSearchCandidate
from umbod.mcp.connectors.native.tools.infrastructure.authorization import (
    ConnectorToolAuthorizationScope,
    UnrestrictedConnectorTools,
)
from umbod.mcp.connectors.native.tools.invocation.errors import ConnectorToolRecoveryResult
from umbod.mcp.connectors.native.tools.runtime.registry import RuntimeConnectorToolRegistry


ExternalFunctions = dict[str, Callable[..., Awaitable[Any]]]
FakeRuntime = Callable[[ExternalFunctions], Awaitable[object]]
ConnectorOperation = Callable[[], Awaitable[ToolResult]]


class FakeRegistry:
    def __init__(self, operation: ConnectorOperation) -> None:
        self._operation = operation

    async def eligible_search_candidates(
        self, authorization_scope: ConnectorToolAuthorizationScope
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

    async def execute_tool(
        self, tool_name: str, arguments: Mapping[str, Any], authorization_scope: ConnectorToolAuthorizationScope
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


async def _unused_openapi_executor(invocation: sandbox.OpenApiCodeModeInvocation) -> JsonValue:
    raise AssertionError("OpenAPI executor should not be called")


async def _successful_connector() -> ToolResult:
    return ToolResult(structured_content={"completed": True})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "safe_error"),
    [(ValueError, "openapi_execution_failed"), (TimeoutError, "openapi_timeout")],
)
async def test_openapi_binding_records_only_safe_failure_details(
    error_type: type[Exception], safe_error: str
) -> None:
    async def executor(invocation: sandbox.OpenApiCodeModeInvocation) -> JsonValue:
        raise error_type("private executor diagnostics")

    calls: list[sandbox.NestedConnectorCall] = []
    bound = sandbox.OpenApiSandboxBinding().bind(executor, calls)

    with pytest.raises(RuntimeError, match=f"^{safe_error}$") as failure:
        await bound(
            connector_id="fake", operation_id="test", path={}, query={},
            headers={"X-Test": "private header"}, body="private body",
        )

    assert failure.value.__context__ is None
    assert calls == [
        sandbox.FailedNestedConnectorCall(
            tool_name="execute_openapi", arguments={"connector_id": "fake", "operation_id": "test"}, error=safe_error
        )
    ]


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
        "42", cast(RuntimeConnectorToolRegistry, FakeRegistry(execute)),
        UnrestrictedConnectorTools(), _unused_openapi_executor,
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
        "42", cast(RuntimeConnectorToolRegistry, FakeRegistry(_successful_connector)),
        UnrestrictedConnectorTools(), _unused_openapi_executor,
    )

    assert result == outcome_type(
        printed_output="completed\n", error=message,
        nested_calls=[
            sandbox.SuccessfulNestedConnectorCall(tool_name="fake_tool", arguments={}, result={"completed": True})
        ],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["openapi", "connector", "runtime"])
async def test_caller_cancellation_propagates_through_sandbox_boundaries(
    make_adapter: Callable[[FakeRuntime], sandbox.FastMcpMontyCodeModeAdapter],
    boundary: Literal["openapi", "connector", "runtime"],
) -> None:
    entered = asyncio.Event()
    blocked = asyncio.Event()

    async def wait_for_cancellation() -> None:
        entered.set()
        await blocked.wait()

    async def connector() -> ToolResult:
        await wait_for_cancellation()
        return await _successful_connector()

    async def executor(invocation: sandbox.OpenApiCodeModeInvocation) -> JsonValue:
        await wait_for_cancellation()
        return {}

    async def run(functions: ExternalFunctions) -> object:
        if boundary == "connector":
            return await functions["fake_tool"]()
        if boundary == "openapi":
            return await functions["execute_openapi"](
                connector_id="fake", operation_id="test", path={}, query={}, headers={}, body={}
            )
        return await wait_for_cancellation()

    async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
        task = tasks.create_task(make_adapter(run).execute(
            "42", cast(RuntimeConnectorToolRegistry, FakeRegistry(connector)),
            UnrestrictedConnectorTools(), executor,
        ))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
