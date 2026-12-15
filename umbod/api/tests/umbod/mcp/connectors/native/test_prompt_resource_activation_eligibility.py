from dataclasses import dataclass
from functools import partial
from inspect import signature

import pytest

from umbod.core.activation import ActivationStatus, CapabilityRef
from tests.support.activation import InMemoryActivationStore
from umbod.core.capabilities import (
    CapabilityIdentity, CapabilityKind, ConnectorStoreCapabilityActivation,
    UnrestrictedCapabilityPermissionPolicy,
)
from umbod.mcp.connectors.native.availability import NativeCapabilityAccess
from umbod.proxies import Model


class ConfigModel(Model):
    token: str


@dataclass
class StubPublishingStore:
    published: bool

    async def is_published(self, connector_id: str) -> bool:
        return self.published


@dataclass
class StubConfigurationStore:
    configuration: Model | None

    async def get_current_configuration(self, connector_id: str) -> Model | None:
        return self.configuration


@pytest.mark.parametrize(("kind", "key"), [
    ("prompt", "forecast_prompt"), ("resource_template", "data://weather/{city}"),
])
@pytest.mark.asyncio
async def test_native_discovery_and_execution_require_activation(kind: CapabilityKind, key: str) -> None:
    activations = InMemoryActivationStore()
    activation = ConnectorStoreCapabilityActivation("native", activations)
    access = NativeCapabilityAccess(
        {"weather": ConfigModel}, StubConfigurationStore(ConfigModel(token="secret")),
        StubPublishingStore(True), activation, activation, UnrestrictedCapabilityPermissionPolicy(),
    )
    identity = CapabilityIdentity(
        connector_kind="native", connector_id="weather", capability_kind=kind, capability_key=key,
    )
    assert not await access.discovery.is_available(identity)
    assert not await access.execution.is_available(identity)
    await activations.set_status(CapabilityRef("native", "weather", kind, key), ActivationStatus.ENABLED)
    assert await access.discovery.is_available(identity)
    assert await access.execution.is_available(identity)


@pytest.mark.asyncio
async def test_guard_preserves_partial_operation_signature() -> None:
    def forecast(prefix: str, city: str) -> str:
        return prefix + city

    activations = InMemoryActivationStore()
    activation = ConnectorStoreCapabilityActivation("native", activations)
    access = NativeCapabilityAccess(
        {"weather": ConfigModel}, StubConfigurationStore(ConfigModel(token="secret")),
        StubPublishingStore(True), activation, activation, UnrestrictedCapabilityPermissionPolicy(),
    )
    identity = CapabilityIdentity(
        connector_kind="native", connector_id="weather", capability_kind="prompt", capability_key="forecast",
    )
    await activations.set_status(CapabilityRef("native", "weather", "prompt", "forecast"), ActivationStatus.ENABLED)
    operation = partial(forecast, "City: ")
    guarded = access.guarded(identity, operation)
    assert signature(guarded) == signature(operation)
    assert await guarded(city="Oslo") == "City: Oslo"
