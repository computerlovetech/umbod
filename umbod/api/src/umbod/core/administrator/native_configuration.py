from dataclasses import dataclass

from umbod.core.configuration import (
    ConnectorCurrentConfigurationStore,
    masked_configuration_dump,
    validate_connector_configuration_input,
)
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.native.registry import ConnectorDefinition, ConnectorRegistry
from umbod.proxies import Model


@dataclass(frozen=True)
class NativeConfiguration:
    definition: ConnectorDefinition
    registry: ConnectorRegistry
    store: ConnectorCurrentConfigurationStore

    async def read(self) -> dict[str, object] | None:
        current = await self.store.get_current_configuration(self.definition.metadata.id)
        return None if current is None else masked_configuration_dump(current)

    async def check(self, values: dict[str, object]) -> ConnectorConfigurationCheckResult:
        validated = await self._validate(values)
        return self.registry.check_configuration(self.definition.metadata.id, validated)

    async def save(self, values: dict[str, object]) -> dict[str, object]:
        validated = await self._validate(values)
        await self.store.save_current_configuration(self.definition.metadata.id, validated)
        return masked_configuration_dump(validated)

    async def _validate(self, values: dict[str, object]) -> Model:
        return await validate_connector_configuration_input(
            connector_id=self.definition.metadata.id,
            schema=self.definition.configuration_schema,
            store=self.store,
            configuration=values,
        )
