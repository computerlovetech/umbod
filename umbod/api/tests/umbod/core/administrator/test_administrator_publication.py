from unittest.mock import AsyncMock

import pytest

from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.administrator.connectors.publication import NativeConnectorPublisher
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.native.registry import InMemoryConnectorRegistry
from umbod.core.publishing import ConnectorPublishingStore
from umbod.proxies import Model


class Configuration(Model):
    token: str


def _check(configuration: Configuration) -> ConnectorConfigurationCheckResult:
    return ConnectorConfigurationCheckResult(valid=configuration.token == "valid", message=configuration.token)


@pytest.mark.asyncio
async def test_native_assessment_redacts_validation_and_publish_rechecks_saved_configuration() -> None:
    registry = InMemoryConnectorRegistry(
        [{
            "id": "native",
            "display_name": "Native",
            "description": "Native connector",
            "capability_description": "Access native capabilities.",
            "extension": {"source": "built-in"},
            "configuration_schema": Configuration,
            "configuration_check": _check,
        }],
        ["native"],
    )
    configurations = InMemoryConnectorCurrentConfigurationStore()
    publishing = AsyncMock(spec=ConnectorPublishingStore)
    publisher = NativeConnectorPublisher(registry, configurations, publishing)
    assert await publisher.assess("missing") == "unavailable"
    assert await publisher.assess("native") == "not_configured"
    await configurations.save_current_configuration("native", Configuration(token="valid"))
    assert await publisher.assess("native") == "ready"
    await configurations.save_current_configuration("native", Configuration(token="secret"))
    assert await publisher.assess("native") == "invalid_configuration"
    assert await publisher.publish("native") == ConnectorConfigurationCheckResult(valid=False, message="secret")
    publishing.publish_connector.assert_not_awaited()
    assert await publisher.unpublish("native") is None
    publishing.unpublish_connector.assert_awaited_once_with("native")
