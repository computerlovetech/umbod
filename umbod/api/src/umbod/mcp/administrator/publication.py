from dataclasses import dataclass

from umbod.core.administrator.connector_configuration import ConnectorConfigurableState
from umbod.core.administrator.connector_configuration.models import ConnectorReference
from umbod.core.administrator.connectors.publication import ConnectorPublication, NativeConnectorPublisher
from umbod.core.capabilities.tools.names import PublicToolNameConflictError
from umbod.core.configuration.exceptions import ConnectorConfigurationError
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorConflictError, DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationUnavailable
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import PersonalOAuthSetupRequired
from umbod.core.connectors.downstream_mcp.publishing import DownstreamConnectorPublisher
from umbod.core.publishing import ConnectorPublicationReader, PublishState
from umbod.core.responses import RetryAdvice
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected

from .operation_results import InspectedConnector


def publication_blocked(reason: str) -> BuiltinToolRejected:
    return operation_rejected(
        "connector_publication_blocked",
        f"Publication blocked: {reason}. Inspect read_connector_configuration and resolve the blocker in Administration before retrying.",
        RetryAdvice.INSPECT_BEFORE_RETRY,
    )


@dataclass(frozen=True)
class ConnectorPublishers:
    native: NativeConnectorPublisher
    downstream: DownstreamConnectorPublisher

    def select(self, connector: ConnectorReference) -> NativeConnectorPublisher | DownstreamConnectorPublisher:
        return self.native if connector.connector_kind == "native" else self.downstream


class PublicationOperations:
    def __init__(self, publishers: ConnectorPublishers, publishing: ConnectorPublicationReader) -> None:
        self._publishers = publishers
        self._publishing = publishing

    async def inspect(self, configuration: ConnectorConfigurableState) -> InspectedConnector:
        connector = configuration.connector
        diagnostic = await self._publishers.select(connector).assess(connector.connector_id)
        published = await self._publishing.is_published(connector.connector_id)
        return InspectedConnector(
            **configuration.model_dump(), publication_state="published" if published else "unpublished",
            can_publish=diagnostic == "ready", diagnostic=diagnostic,
        )

    async def apply(self, connector: ConnectorReference, state: PublishState) -> None:
        publication = ConnectorPublication(self._publishers.select(connector), connector.connector_id)
        try:
            rejected = await publication.apply(state)
        except (
            ConnectorConfigurationError, DownstreamConnectorNotFoundError, DownstreamConnectorConflictError,
            PublicToolNameConflictError, PersonalOAuthSetupRequired, PersonalOAuthConfigurationUnavailable,
        ):
            raise publication_blocked("connector or publication prerequisites changed") from None
        if rejected is not None:
            raise publication_blocked(rejected if isinstance(rejected, str) else "invalid_configuration")
