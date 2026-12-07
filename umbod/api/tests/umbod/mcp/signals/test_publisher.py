from asyncio import CancelledError
from dataclasses import FrozenInstanceError
from functools import partial
from typing import Literal
from unittest.mock import Mock

import pytest

from tests.support.application_failures import CapturingApplicationFailures
from tests.support.signals import InMemorySignalFailureHandler
from umbod.core.diagnostics import PublishingSignalFailureHandler
from umbod.core.invocation.diagnostics import NoInvocationFailureDiagnostic
from umbod.core.invocation.failure_evidence import InvocationFailureOrigin, InvocationReturnedFailure
from umbod.mcp.signals import McpInvocationPublisher, McpSignals, McpToolIdentity, McpToolInvocationCompleted, McpToolInvocationFailureCategory
from umbod.mcp.signals.lifecycle import McpToolInvocationLifecycle, UnavailableToolInvocationLifecycle
from umbod.mcp.signals.ports import McpInvocationPublishing
from umbod.mcp.signals.publisher import IsolatedInvocationPublishing


def test_unavailable_lifecycle_is_immutable() -> None:
    lifecycle = UnavailableToolInvocationLifecycle()

    with pytest.raises(FrozenInstanceError):
        setattr(lifecycle, "__dataclass_fields__", {})


def test_unavailable_completion_publishes_no_invocation() -> None:
    signals = McpSignals(InMemorySignalFailureHandler())
    events: list[McpToolInvocationCompleted] = []
    signals.invocation_completed.connect("capture", events.append)
    publisher = McpInvocationPublisher(signals)
    lifecycle = UnavailableToolInvocationLifecycle()

    publisher.succeeded(lifecycle)
    publisher.failed(lifecycle, McpToolInvocationFailureCategory.UNEXPECTED_ERROR, NoInvocationFailureDiagnostic(), InvocationReturnedFailure(InvocationFailureOrigin.INTERNAL))
    publisher.succeeded(lifecycle)

    assert events == []


def test_start_failure_returns_unavailable_and_reports_sanitized_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    failures = CapturingApplicationFailures()
    publisher = IsolatedInvocationPublishing(McpInvocationPublisher(McpSignals(PublishingSignalFailureHandler(failures))))
    monkeypatch.setattr(McpToolInvocationLifecycle, "start", Mock(side_effect=RuntimeError("private-start-token")))

    lifecycle = publisher.start(McpToolIdentity("tool", None, None))

    assert isinstance(lifecycle, UnavailableToolInvocationLifecycle)
    assert len(failures.events) == 1
    assert dict(failures.events[0].attributes)["exception.type"] == "RuntimeError"
    assert "private-start-token" not in failures.events[0].model_dump_json()


@pytest.mark.parametrize("completion", ["succeeded", "failed"])
def test_completion_failure_reports_once_and_does_not_publish_on_retry(
    completion: Literal["succeeded", "failed"], monkeypatch: pytest.MonkeyPatch,
) -> None:
    failures = CapturingApplicationFailures()
    signals = McpSignals(PublishingSignalFailureHandler(failures))
    completions: list[McpToolInvocationCompleted] = []
    signals.invocation_completed.connect("capture", completions.append)
    publisher = IsolatedInvocationPublishing(McpInvocationPublisher(signals))
    lifecycle = publisher.start(McpToolIdentity("tool", None, None))
    monkeypatch.setattr(McpToolInvocationLifecycle, completion, Mock(side_effect=RuntimeError("private-completion-token")))

    if completion == "succeeded":
        publisher.succeeded(lifecycle)
    else:
        publisher.failed(lifecycle, McpToolInvocationFailureCategory.UNEXPECTED_ERROR, NoInvocationFailureDiagnostic(), InvocationReturnedFailure(InvocationFailureOrigin.INTERNAL))
    publisher.succeeded(lifecycle)
    publisher.failed(lifecycle, McpToolInvocationFailureCategory.UNEXPECTED_ERROR, NoInvocationFailureDiagnostic(), InvocationReturnedFailure(InvocationFailureOrigin.INTERNAL))

    assert completions == []
    assert len(failures.events) == 1
    assert dict(failures.events[0].attributes)["exception.type"] == "RuntimeError"
    assert "private-completion-token" not in failures.events[0].model_dump_json()


@pytest.mark.parametrize("stage", ["start", "succeeded", "failed"])
@pytest.mark.parametrize("interruption", [CancelledError, KeyboardInterrupt])
def test_publisher_propagates_interruption_without_reporting_failure(
    stage: Literal["start", "succeeded", "failed"], interruption: type[BaseException], monkeypatch: pytest.MonkeyPatch,
) -> None:
    failures = CapturingApplicationFailures()
    publisher = IsolatedInvocationPublishing(McpInvocationPublisher(McpSignals(PublishingSignalFailureHandler(failures))))
    identity = McpToolIdentity("tool", None, None)
    lifecycle = publisher.start(identity)
    operations = {
        "start": partial(publisher.start, identity),
        "succeeded": partial(publisher.succeeded, lifecycle),
        "failed": partial(
            publisher.failed, lifecycle, McpToolInvocationFailureCategory.UNEXPECTED_ERROR,
            NoInvocationFailureDiagnostic(), InvocationReturnedFailure(InvocationFailureOrigin.INTERNAL),
        ),
    }
    error = interruption()
    monkeypatch.setattr(McpToolInvocationLifecycle, stage, Mock(side_effect=error))

    with pytest.raises(interruption) as raised:
        operations[stage]()

    assert raised.value is error
    assert failures.events == []


@pytest.mark.parametrize("interruption", [CancelledError, KeyboardInterrupt])
def test_report_failure_propagates_reporter_interruption(interruption: type[BaseException]) -> None:
    reporter = Mock(spec=McpInvocationPublishing)
    interrupt = interruption()
    reporter.report_failure.side_effect = interrupt
    publisher = IsolatedInvocationPublishing(reporter)
    error = RuntimeError("invocation observation failed")

    with pytest.raises(interruption) as raised:
        publisher.report_failure("invocation.start", error)

    assert raised.value is interrupt
    reporter.report_failure.assert_called_once_with("invocation.start", error)


@pytest.mark.parametrize("first_completion", ["success", "failure"])
def test_active_lifecycle_suppresses_duplicate_mixed_completions(first_completion: str) -> None:
    signals = McpSignals(InMemorySignalFailureHandler())
    events: list[McpToolInvocationCompleted] = []
    signals.invocation_completed.connect("capture", events.append)
    publisher = McpInvocationPublisher(signals)
    lifecycle = publisher.start(McpToolIdentity("tool", None, None))
    evidence = InvocationReturnedFailure(InvocationFailureOrigin.INTERNAL)

    if first_completion == "success":
        publisher.succeeded(lifecycle)
    else:
        publisher.failed(lifecycle, McpToolInvocationFailureCategory.UNEXPECTED_ERROR, NoInvocationFailureDiagnostic(), evidence)
    publisher.succeeded(lifecycle)
    publisher.failed(lifecycle, McpToolInvocationFailureCategory.UNEXPECTED_ERROR, NoInvocationFailureDiagnostic(), evidence)

    assert len(events) == 1
    assert events[0].outcome.value == first_completion
