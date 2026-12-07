from asyncio import CancelledError
from unittest.mock import Mock

import pytest

from umbod.core.signals import SignalFailureHandler
from umbod.mcp.signals import McpSignals


def test_report_failure_isolates_failure_handler_exception() -> None:
    handler = Mock(spec=SignalFailureHandler)
    handler.handles.side_effect = RuntimeError("reporting unavailable")
    signals = McpSignals(handler)
    error = ValueError("receiver failed")

    signals.report_failure("mcp.inventory.metrics", error)

    handler.handles.assert_called_once_with("mcp.inventory.metrics", error)


@pytest.mark.parametrize("interrupt", [CancelledError, KeyboardInterrupt])
def test_report_failure_propagates_failure_handler_interrupt(interrupt: type[BaseException]) -> None:
    handler = Mock(spec=SignalFailureHandler)
    interruption = interrupt()
    handler.handles.side_effect = interruption
    signals = McpSignals(handler)

    with pytest.raises(interrupt) as caught:
        signals.report_failure("mcp.inventory.metrics", ValueError("receiver failed"))

    assert caught.value is interruption
