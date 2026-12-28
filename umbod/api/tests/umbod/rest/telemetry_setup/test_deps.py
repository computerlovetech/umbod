import pytest
from tests.persistence_runtime import create_inmemory_runtime

from umbod.config import AppConfig
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.telemetry_setup.deps import get_telemetry_setup_configuration
from umbod.rest.telemetry_setup.models import UnavailableTelemetrySetup


@pytest.mark.anyio
async def test_disabled_receiver_takes_precedence_over_missing_collector_url(settings: AppConfig) -> None:
    settings.otlp_receiver.enabled = False
    settings.endpoints.collector_base_url = ""
    runtime = create_inmemory_runtime()
    try:
        factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
        configuration = get_telemetry_setup_configuration(factories)
        assert configuration == UnavailableTelemetrySetup(status="unavailable", reason="disabled")
    finally:
        await runtime.shutdown()
