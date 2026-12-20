from collections.abc import Awaitable, Callable
from functools import partial

from umbod.core.administrator.connector_configuration.models import ConnectorReference
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.invocation.policy import ConnectorKind
from umbod.core.invocation.policy_store import connector_policy_revisions
from umbod.core.persistence import DatabaseSession


def policy_revisions(
    kind: ConnectorKind, connector_id: str,
) -> Callable[[DatabaseSession], Awaitable[tuple[tuple[str, int], ...]]]:
    return partial(connector_policy_revisions, connector_kind=kind, connector_id=connector_id)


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
