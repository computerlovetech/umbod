from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, PublishingSignalFailureHandler
from umbod.core.signals import Signal
from umbod.mcp.usage.statistics import UsageDropReason, UsageObservations

from .conftest import FailureCollector


def test_usage_drop_survives_a_failing_diagnostic_receiver() -> None:
    def failing_receiver(event: ApplicationFailure) -> None:
        raise RuntimeError('SECRET receiver failure')

    receiver_failures = FailureCollector()
    signal = Signal[ApplicationFailure](PublishingSignalFailureHandler(receiver_failures))
    signal.connect('failing', failing_receiver)
    notifications = FailureCollector()
    signal.connect('notifications', notifications.send)
    observations = UsageObservations(signal, lambda: 0.0)

    observations.drop(UsageDropReason.OVERFLOW, 1)

    assert dict(observations.statistics.dropped)[UsageDropReason.OVERFLOW] == 1
    assert [event.kind for event in notifications.events] == [ApplicationFailureKind.USAGE_OVERFLOW]
    assert [event.kind for event in receiver_failures.events] == [ApplicationFailureKind.SIGNAL_RECEIVER]
    assert 'SECRET' not in repr(receiver_failures.events)
