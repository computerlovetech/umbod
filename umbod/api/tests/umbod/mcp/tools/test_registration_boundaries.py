from asyncio import CancelledError
from dataclasses import dataclass

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import AuthorizationError
from fastmcp.tools import ToolResult
from mcp.shared.exceptions import MCPError

from tests.support.signals import InMemorySignalFailureHandler
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, PublishingSignalFailureHandler
from umbod.core.invocation.failure_evidence import InvocationExceptionEvidence
from umbod.core.signals import Signal
from umbod.mcp.responses.adapter import RESPONSE_METADATA_KEY
from umbod.mcp.signals import McpInvocationPublisher, McpSignals, McpToolInvocationCompleted, McpToolInvocationFailed
from umbod.mcp.signals.events import McpToolInvocationFailureCategory
from umbod.mcp.tools.registration import McpObservedToolRegistrar


@dataclass(frozen=True)
class ObservedRegistration:
    registrar: McpObservedToolRegistrar
    completions: list[McpToolInvocationCompleted]
    application_failures: list[ApplicationFailure]


@pytest.fixture
def registration() -> ObservedRegistration:
    failures: list[ApplicationFailure] = []
    completions: list[McpToolInvocationCompleted] = []
    channel: Signal[ApplicationFailure] = Signal(InMemorySignalFailureHandler())
    channel.connect("capture", failures.append)
    signals = McpSignals(PublishingSignalFailureHandler(channel))
    signals.invocation_completed.connect("capture", completions.append)
    return ObservedRegistration(McpObservedToolRegistrar(FastMCP(), McpInvocationPublisher(signals)), completions, failures)


@pytest.mark.asyncio
async def test_unmodified_tool_reraises_unexpected_failure_but_publishes_safe_evidence(
    registration: ObservedRegistration,
) -> None:
    error = RuntimeError("private-operation-detail")

    async def invoke() -> ToolResult:
        raise error

    tool = registration.registrar.register(invoke, name="connector", description="Run.", auth=None)
    with pytest.raises(RuntimeError) as raised:
        await tool.run({})

    assert raised.value is error
    assert len(registration.completions) == 1
    event = registration.completions[0]
    assert isinstance(event, McpToolInvocationFailed)
    assert isinstance(event.evidence, InvocationExceptionEvidence)
    assert event.evidence.exception_type == "RuntimeError"
    assert "private-operation-detail" not in repr(event)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [AuthorizationError("Denied"), MCPError(-32021, "Unavailable"), CancelledError()])
async def test_builtin_tool_leaves_native_failures_untranslated(
    registration: ObservedRegistration, error: BaseException,
) -> None:
    async def invoke() -> ToolResult:
        raise error

    tool = registration.registrar.register(invoke, name="builtin", description="Run.", auth=None, builtin_response=True)
    with pytest.raises(type(error)) as raised:
        await tool.run({})

    assert raised.value is error
    assert registration.completions == []
    assert registration.application_failures == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("is_error", "outcome"), [(False, "success"), (True, "failure")])
async def test_classifier_failure_preserves_builtin_result_and_reports_safe_failure_evidence(
    registration: ObservedRegistration, is_error: bool, outcome: str,
) -> None:
    returned = ToolResult(structured_content={"value": 4}, is_error=is_error)

    async def invoke() -> ToolResult:
        return returned

    def classify(result: ToolResult) -> bool:
        raise RuntimeError("private-classifier-detail")

    tool = registration.registrar.register(
        invoke, name="builtin", description="Run.", auth=None, builtin_response=True, result_is_error=classify,
    )
    result = await tool.run({})

    assert result.is_error is is_error
    assert result.structured_content == returned.structured_content
    assert result.meta[RESPONSE_METADATA_KEY]["guidance"]["outcome"] == outcome
    assert "private-classifier-detail" not in repr(result)
    assert len(registration.application_failures) == 1
    diagnostic = registration.application_failures[0]
    assert diagnostic.kind is ApplicationFailureKind.SIGNAL_RECEIVER
    assert dict(diagnostic.attributes)["exception.type"] == "RuntimeError"
    assert "private-classifier-detail" not in diagnostic.model_dump_json()
    assert len(registration.completions) == 1
    event = registration.completions[0]
    assert isinstance(event, McpToolInvocationFailed)
    assert event.failure_category is McpToolInvocationFailureCategory.UNEXPECTED_ERROR
    assert "private-classifier-detail" not in repr(event)


@pytest.mark.asyncio
async def test_classifier_cancellation_is_not_reported_as_an_observation_failure(
    registration: ObservedRegistration,
) -> None:
    cancellation = CancelledError()

    async def invoke() -> ToolResult:
        return ToolResult(structured_content={"value": 4})

    def classify(result: ToolResult) -> bool:
        raise cancellation

    tool = registration.registrar.register(
        invoke, name="builtin", description="Run.", auth=None, builtin_response=True, result_is_error=classify,
    )
    with pytest.raises(CancelledError) as raised:
        await tool.run({})

    assert raised.value is cancellation
    assert registration.completions == []
    assert registration.application_failures == []
