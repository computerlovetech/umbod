from umbod.core.administrator.connector_configuration.models import ConnectorReference
from umbod.core.capabilities import CapabilityIdentity


class InMemoryConnectorConfigurationCatalog:
    def __init__(
        self,
        connectors: tuple[ConnectorReference, ...],
        capabilities: tuple[CapabilityIdentity, ...],
    ) -> None:
        self._connectors = connectors
        self._capabilities = capabilities

    def requires_direct_tools(self, connector: ConnectorReference) -> bool:
        return False

    async def has_connector(self, connector: ConnectorReference) -> bool:
        return connector in self._connectors

    async def list_capabilities(
        self, connector: ConnectorReference
    ) -> tuple[CapabilityIdentity, ...]:
        return tuple(
            identity
            for identity in self._capabilities
            if identity.connector_kind == connector.connector_kind
            and identity.connector_id == connector.connector_id
        )
