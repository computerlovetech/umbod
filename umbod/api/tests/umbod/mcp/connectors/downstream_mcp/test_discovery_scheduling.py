from umbod.mcp.connectors.downstream_mcp.discovery_scheduling import (
    ConnectorDiscoverySchedule,
    ConnectorDiscoveryScheduleOptions,
)


def test_backoff_remains_capped_after_a_long_failure_streak() -> None:
    schedule = ConnectorDiscoverySchedule(
        ConnectorDiscoveryScheduleOptions(10, 0.25, 40), lambda: 100.0, lambda: 1.0,
    )
    for _ in range(1200):
        failures = schedule.record_failure("weather")

    assert failures == 1200
    assert not schedule.is_due("weather", 149.9)
    assert schedule.is_due("weather", 150.0)
