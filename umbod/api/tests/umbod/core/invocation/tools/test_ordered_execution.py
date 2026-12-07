import asyncio
from dataclasses import dataclass

import pytest

from umbod.core.invocation.failure_evidence import (
    InvocationFailureOrigin,
    capture_returned_failure,
    current_invocation_failure,
    invocation_failure_scope,
)
from umbod.core.invocation.tools.ordered_execution import (
    OrderedExecutionRunner,
    PreparedExecution,
    ToolExecutionFailed,
    ToolExecutionOutcome,
    ToolExecutionSucceeded,
)


@dataclass(frozen=True)
class CalculationRequest:
    quantity: int


class CalculationInterceptor:
    def __init__(self, events: list[object]) -> None:
        self._events = events

    async def before_tool_preparation(self, request: CalculationRequest) -> object:
        self._events.append(("requested", request.quantity))
        return request.quantity

    async def before_tool_execution(self, context: int, state: object) -> None:
        self._events.append(("prepared", context, state))

    async def after_tool_execution(
        self, request: CalculationRequest, outcome: ToolExecutionOutcome, state: object
    ) -> None:
        self._events.append(("finished", request.quantity, outcome, state))


class FailingCleanupInterceptor(CalculationInterceptor):
    def __init__(self, events: list[object], error: BaseException) -> None:
        super().__init__(events)
        self._error = error

    async def after_tool_execution(
        self, request: CalculationRequest, outcome: ToolExecutionOutcome, state: object
    ) -> None:
        self._events.append(("cleanup failed", self._error, outcome))
        raise self._error


async def _prepare_calculation() -> PreparedExecution[int, int]:
    async def operation() -> int:
        return 12

    return PreparedExecution(context=12, operation=operation)


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, SystemExit, BaseException])
@pytest.mark.asyncio
async def test_runner_unwinds_remaining_interceptors_before_raising_cleanup_interrupt(
    error_type: type[BaseException],
) -> None:
    events: list[object] = []
    interrupt = error_type("interrupted")
    secondary_error = RuntimeError("secondary cleanup failure")
    runner = OrderedExecutionRunner[CalculationRequest, int, int](
        (
            CalculationInterceptor(events),
            FailingCleanupInterceptor(events, secondary_error),
            FailingCleanupInterceptor(events, interrupt),
        )
    )

    with pytest.raises(error_type) as raised:
        await runner.execute(CalculationRequest(quantity=3), _prepare_calculation)

    outcome = ToolExecutionSucceeded(12)
    assert raised.value is interrupt
    assert events[-3:] == [
        ("cleanup failed", interrupt, outcome),
        ("cleanup failed", secondary_error, outcome),
        ("finished", 3, outcome, 3),
    ]


@pytest.mark.parametrize("error_type", [RuntimeError, KeyboardInterrupt, SystemExit, asyncio.CancelledError])
@pytest.mark.asyncio
async def test_runner_preserves_primary_error_after_cleanup_failure(error_type: type[BaseException]) -> None:
    events: list[object] = []
    primary_error = error_type("operation failed")
    cleanup_error = ValueError("cleanup failed")
    runner = OrderedExecutionRunner[CalculationRequest, int, int](
        (CalculationInterceptor(events), FailingCleanupInterceptor(events, cleanup_error))
    )

    async def prepare() -> PreparedExecution[int, int]:
        async def operation() -> int:
            raise primary_error

        return PreparedExecution(context=12, operation=operation)

    with pytest.raises(error_type) as raised:
        await runner.execute(CalculationRequest(quantity=3), prepare)

    outcome = ToolExecutionFailed(primary_error)
    assert raised.value is primary_error
    assert events[-2:] == [("cleanup failed", cleanup_error, outcome), ("finished", 3, outcome, 3)]


@pytest.mark.asyncio
async def test_runner_prioritizes_cleanup_cancellation_after_attempting_all_cleanup() -> None:
    events: list[object] = []
    interrupt = KeyboardInterrupt("interrupted")
    cancellation = asyncio.CancelledError("cancelled")
    runner = OrderedExecutionRunner[CalculationRequest, int, int](
        (
            CalculationInterceptor(events),
            FailingCleanupInterceptor(events, cancellation),
            FailingCleanupInterceptor(events, interrupt),
        )
    )

    with pytest.raises(asyncio.CancelledError) as raised:
        await runner.execute(CalculationRequest(quantity=3), _prepare_calculation)

    outcome = ToolExecutionSucceeded(12)
    assert raised.value is cancellation
    assert events[-3:] == [
        ("cleanup failed", interrupt, outcome),
        ("cleanup failed", cancellation, outcome),
        ("finished", 3, outcome, 3),
    ]


@pytest.mark.asyncio
async def test_ordered_pipeline_runs_with_a_calculation_request_and_context() -> None:
    events: list[object] = []
    request = CalculationRequest(quantity=3)
    pipeline = OrderedExecutionRunner[CalculationRequest, int, int](
        (CalculationInterceptor(events),)
    )

    async def prepare() -> PreparedExecution[int, int]:
        total = request.quantity * 4

        async def operation() -> int:
            events.append(("calculated", total))
            return total

        return PreparedExecution(context=total, operation=operation)

    result = await pipeline.execute(request, prepare)

    assert result == 12
    assert events == [
        ("requested", 3),
        ("prepared", 12, 3),
        ("calculated", 12),
        ("finished", 3, ToolExecutionSucceeded(12), 3),
    ]


@pytest.mark.asyncio
async def test_runner_preserves_failure_evidence_for_the_enclosing_invocation() -> None:
    runner = OrderedExecutionRunner[CalculationRequest, int, str](())

    async def prepare() -> PreparedExecution[int, str]:
        async def operation() -> str:
            capture_returned_failure(InvocationFailureOrigin.INTERNAL)
            return "failed"

        return PreparedExecution(context=0, operation=operation)

    with invocation_failure_scope():
        assert await runner.execute(CalculationRequest(quantity=0), prepare) == "failed"
        evidence = current_invocation_failure()
        assert evidence is not None
        assert evidence.origin is InvocationFailureOrigin.INTERNAL
