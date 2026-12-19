from typing import Literal

from umbod.core.capabilities.tools.names import PublicToolIdentitySource, PublicToolNameConflictError
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError, DownstreamConnectorUnavailableError
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationUnavailable
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import PersonalOAuthSetupRequired
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.connectors.downstream_mcp.management.queries import DownstreamConnectorQueries
from umbod.core.connectors.downstream_mcp.management.unit_of_work import DownstreamConnectorUnitOfWork, PublishDownstreamConnectorAggregate


class DownstreamConnectorPublisher:
    def __init__(
        self,
        publishing: ConnectorPublishingStore,
        queries: DownstreamConnectorQueries,
        unit_of_work: DownstreamConnectorUnitOfWork,
        identity_source: PublicToolIdentitySource,
        personal_oauth_redirect_uri: str,
    ) -> None:
        self._publishing = publishing
        self._queries = queries
        self._unit_of_work = unit_of_work
        self._identity_source = identity_source
        self._personal_oauth_redirect_uri = personal_oauth_redirect_uri

    async def _command(self, connector_id: str) -> PublishDownstreamConnectorAggregate:
        return PublishDownstreamConnectorAggregate(
            connector_id=connector_id,
            native_identities=await self._identity_source.identities(),
            personal_oauth_redirect_uri=self._personal_oauth_redirect_uri,
        )

    async def assess(self, connector_id: str) -> Literal[
        "ready", "unavailable", "discovery_required", "oauth_setup_required", "tool_name_conflict"
    ]:
        try:
            await self._unit_of_work.check_publication(await self._command(connector_id))
        except DownstreamConnectorNotFoundError:
            return "unavailable"
        except (PersonalOAuthSetupRequired, PersonalOAuthConfigurationUnavailable):
            return "oauth_setup_required"
        except DownstreamConnectorUnavailableError:
            return "discovery_required"
        except PublicToolNameConflictError:
            return "tool_name_conflict"
        return "ready"

    async def publish(self, connector_id: str) -> None:
        await self._unit_of_work.publish(await self._command(connector_id))

    async def unpublish(self, connector_id: str) -> None:
        await self._queries.get(connector_id)
        if await self._publishing.is_published(connector_id):
            await self._publishing.unpublish_connector(connector_id)
