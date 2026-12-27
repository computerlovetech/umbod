from umbod.core.administrator.connector_configuration import ConnectorConfigurableState
from umbod.core.administrator.connector_configuration.models import ConnectorReference
from umbod.core.administrator.connectors.publication import ConnectorPublication
from umbod.core.capabilities.tools.names import PublicToolNameConflictError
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


class PublicationOperations:
    def __init__(self, publisher: DownstreamConnectorPublisher, publishing: ConnectorPublicationReader) -> None:
        self._publisher = publisher
        self._publishing = publishing

    async def inspect(self, configuration: ConnectorConfigurableState) -> InspectedConnector:
        connector = configuration.connector
        diagnostic = await self._publisher.assess(connector.connector_id)
        published = await self._publishing.is_published(connector.connector_id)
        return InspectedConnector(
            **configuration.model_dump(), publication_state="published" if published else "unpublished",
            can_publish=diagnostic == "ready", diagnostic=diagnostic,
        )

    async def apply(self, connector: ConnectorReference, state: PublishState) -> None:
        publication = ConnectorPublication(self._publisher, connector.connector_id)
        try:
            await publication.apply(state)
        except (
            DownstreamConnectorNotFoundError, DownstreamConnectorConflictError,
            PublicToolNameConflictError, PersonalOAuthSetupRequired, PersonalOAuthConfigurationUnavailable,
        ):
            raise publication_blocked("connector or publication prerequisites changed") from None
