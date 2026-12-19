from dataclasses import dataclass
from typing import Literal, Protocol

from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.configuration.exceptions import ConnectorConfigurationError
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.native.registry import ConnectorDefinitionFilter, ConnectorRegistry
from umbod.core.publishing import ConnectorPublishingStore, PublishState


type PublicationRejection = Literal["unavailable", "not_configured"] | ConnectorConfigurationCheckResult


class Publisher[Identifier](Protocol):
    async def publish(self, connector_id: Identifier) -> PublicationRejection | None: ...

    async def unpublish(self, connector_id: Identifier) -> PublicationRejection | None: ...


@dataclass(frozen=True)
class ConnectorPublication[Identifier]:
    publisher: Publisher[Identifier]
    connector_id: Identifier

    async def apply(self, state: PublishState) -> PublicationRejection | None:
        if state == "published":
            return await self.publisher.publish(self.connector_id)
        return await self.publisher.unpublish(self.connector_id)


@dataclass(frozen=True)
class NativeConnectorPublisher:
    registry: ConnectorRegistry
    configurations: ConnectorCurrentConfigurationStore
    publishing: ConnectorPublishingStore

    def _available(self, connector_id: str) -> bool:
        return self.registry.get_connector_definition(
            connector_id, ConnectorDefinitionFilter(availability="available")
        ) is not None

    async def _check(self, connector_id: str) -> PublicationRejection | Literal["ready"]:
        if not self._available(connector_id):
            return "unavailable"
        configuration = await self.configurations.get_current_configuration(connector_id)
        if configuration is None:
            return "not_configured"
        result = self.registry.check_configuration(connector_id, configuration)
        return "ready" if result.valid else result

    async def assess(self, connector_id: str) -> Literal["ready", "unavailable", "not_configured", "invalid_configuration"]:
        try:
            result = await self._check(connector_id)
        except ConnectorConfigurationError:
            return "invalid_configuration"
        if isinstance(result, ConnectorConfigurationCheckResult):
            return "invalid_configuration"
        return result

    async def publish(self, connector_id: str) -> PublicationRejection | None:
        result = await self._check(connector_id)
        if result != "ready":
            return result
        await self.publishing.publish_connector(connector_id)
        return None

    async def unpublish(self, connector_id: str) -> PublicationRejection | None:
        if not self._available(connector_id):
            return "unavailable"
        await self.publishing.unpublish_connector(connector_id)
        return None
