import ast
import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextvars import Context, copy_context
from typing import TYPE_CHECKING, Any, Literal

from fastmcp.experimental.transforms.code_mode import MontySandboxProvider
from fastmcp.tools import ToolResult
from pydantic import JsonValue, TypeAdapter

from umbod.proxies import Model
from umbod.mcp.responses.adapter import GuidedToolResult
from umbod.mcp.tools.gateway.authorization import (
    ConnectorToolAuthorizationScope,
)
from umbod.mcp.tools.gateway.search import ConnectorToolSearchCandidate
from umbod.core.connectors.sdk.managed.tool_names import SDK_CODE_FUNCTION_PREFIX
from umbod.mcp.connectors.recovery import ConnectorToolRecoveryResult


if TYPE_CHECKING:
    from .runtime import ToolExposureRuntime


class SuccessfulNestedConnectorCall(Model):
    tool_name: str
    arguments: Mapping[str, Any]
    outcome: Literal["success"] = "success"
    result: Any


class FailedNestedConnectorCall(Model):
    tool_name: str
    arguments: Mapping[str, Any]
    outcome: Literal["failure"] = "failure"
    error: str


NestedConnectorCall = SuccessfulNestedConnectorCall | FailedNestedConnectorCall


class SuccessfulCodeExecution(Model):
    outcome: Literal["success"] = "success"
    final_value: Any
    printed_output: str
    nested_calls: list[NestedConnectorCall]


class FailedCodeExecution(Model):
    outcome: Literal["failure"] = "failure"
    printed_output: str
    error: str
    nested_calls: list[NestedConnectorCall]


class TimedOutCodeExecution(Model):
    outcome: Literal["timeout"] = "timeout"
    printed_output: str
    error: str
    nested_calls: list[NestedConnectorCall]


CodeExecutionResult = SuccessfulCodeExecution | FailedCodeExecution | TimedOutCodeExecution


class _AwaitConnectorCalls(ast.NodeTransformer):
    def __init__(self, tool_names: set[str]) -> None:
        self._tool_names = tool_names

    def visit_Call(self, node: ast.Call) -> ast.AST:
        updated = self.generic_visit(node)
        if (
            isinstance(updated, ast.Call)
            and isinstance(updated.func, ast.Name)
            and updated.func.id in self._tool_names
        ):
            if updated.func.id == "print":
                updated.func.id = (
                    "_codemode_print_empty"
                    if not updated.args and not updated.keywords
                    else "_codemode_print"
                )
            return ast.copy_location(ast.Await(value=updated), updated)
        return updated


_SDK_ARGUMENTS_ADAPTER = TypeAdapter(dict[str, JsonValue])
_CONNECTOR_EXECUTION_FAILED = "connector_execution_failed"
NestedToolInvoker = Callable[[str, dict[str, Any]], Awaitable[Any]]


class FastMcpMontyCodeModeAdapter:
    def __init__(self, timeout_seconds: float) -> None:
        self._sandbox = MontySandboxProvider(limits={"max_feed_duration_secs": timeout_seconds})
        self._timeout_seconds = timeout_seconds

    async def execute(
        self,
        code: str,
        registry: "ToolExposureRuntime",
        authorization_scope: ConnectorToolAuthorizationScope,
    ) -> CodeExecutionResult:
        request_context = copy_context()
        candidates = await registry.gateway_candidates(authorization_scope, route="execute_code")
        nested_calls: list[NestedConnectorCall] = []
        printed_lines: list[str] = []
        pending_calls = 0

        async def invoke(tool_name: str, arguments: dict[str, Any]) -> Any:
            nonlocal pending_calls
            pending_calls += 1
            try:
                result = await registry.execute_gateway_tool(tool_name, arguments, authorization_scope, route="execute_code")
                call = _connector_call_outcome(tool_name, result)
            except Exception:
                call = FailedNestedConnectorCall(
                    tool_name=tool_name, arguments={}, error=_CONNECTOR_EXECUTION_FAILED
                )
            pending_calls -= 1
            nested_calls.append(call)
            if isinstance(call, FailedNestedConnectorCall):
                raise RuntimeError(_CONNECTOR_EXECUTION_FAILED) from None
            return call.result

        external_functions = self._bind_tools(candidates, invoke, request_context)
        tool_names = set(external_functions)

        async def capture_empty_print() -> None:
            printed_lines.append("")

        async def capture_print(value: Any) -> None:
            printed_lines.append(str(value))

        external_functions["_codemode_print_empty"] = capture_empty_print
        external_functions["_codemode_print"] = capture_print
        tool_names.add("print")
        try:
            tree = ast.parse(code)
            transformed = _AwaitConnectorCalls(tool_names).visit(tree)
            ast.fix_missing_locations(transformed)
            async with asyncio.timeout(self._timeout_seconds):
                final_value = await self._sandbox.run(
                    ast.unparse(transformed), external_functions=external_functions
                )
        except Exception as error:
            printed_output = "".join(f"{line}\n" for line in printed_lines)
            if _is_timeout_error(error):
                return TimedOutCodeExecution(
                    printed_output=printed_output,
                    error=(
                        "Code execution timed out. A connector operation may have completed. "
                        "Operation state: unknown. Retry advice: inspect_before_retry. "
                        "Do not retry automatically; inspect the operation state before retrying."
                        if pending_calls else "Code execution timed out."
                    ),
                    nested_calls=nested_calls,
                )
            return FailedCodeExecution(
                printed_output=printed_output,
                error="Code execution failed.",
                nested_calls=nested_calls,
            )
        return SuccessfulCodeExecution(
            final_value=final_value,
            printed_output="".join(f"{line}\n" for line in printed_lines),
            nested_calls=nested_calls,
        )

    def _bind_tools(
        self,
        candidates: list[ConnectorToolSearchCandidate],
        invoke: NestedToolInvoker,
        request_context: Context,
    ) -> dict[str, Callable[..., Awaitable[Any]]]:
        bindings: dict[str, Callable[..., Awaitable[Any]]] = {}
        for candidate in candidates:
            name = candidate.code_function_name or candidate.tool_name
            if name.startswith(SDK_CODE_FUNCTION_PREFIX):
                bindings[name] = self._bound_sdk_invoker(invoke, candidate.tool_name, request_context)
            else:
                bindings[name] = self._bound_invoker(invoke, candidate.tool_name)
        return bindings

    @staticmethod
    def _bound_sdk_invoker(
        invoke: NestedToolInvoker, tool_name: str, request_context: Context,
    ) -> Callable[..., Awaitable[Any]]:
        async def call(**arguments: JsonValue) -> Any:
            async def dispatch() -> Any:
                return await invoke(tool_name, _SDK_ARGUMENTS_ADAPTER.validate_python(arguments))

            return await asyncio.create_task(dispatch(), context=request_context.copy())

        return call

    @staticmethod
    def _bound_invoker(invoke: NestedToolInvoker, tool_name: str) -> Callable[..., Awaitable[Any]]:
        async def call(**arguments: Any) -> Any:
            return await invoke(tool_name, arguments)

        return call


def _connector_call_outcome(tool_name: str, result: ToolResult) -> NestedConnectorCall:
    if isinstance(result, GuidedToolResult) and result.is_error:
        return FailedNestedConnectorCall(tool_name=tool_name, arguments={}, error=result.failure_guidance())
    if isinstance(result, ConnectorToolRecoveryResult):
        return FailedNestedConnectorCall(
            tool_name=tool_name,
            arguments={},
            error=result.recovery_guidance or _CONNECTOR_EXECUTION_FAILED,
        )
    if result.is_error:
        return FailedNestedConnectorCall(
            tool_name=tool_name, arguments={}, error=_CONNECTOR_EXECUTION_FAILED
        )
    return SuccessfulNestedConnectorCall(
        tool_name=tool_name, arguments={}, result=result.structured_content
    )


def _is_timeout_error(error: Exception) -> bool:
    return isinstance(error, TimeoutError) or "time limit exceeded" in str(error).lower()
