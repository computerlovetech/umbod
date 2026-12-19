import json
from dataclasses import dataclass

from mcp.types import InputRequiredResult

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal, ConnectorConfigurableState
from umbod.core.administrator.connector_configuration.models import ConnectorReference
from umbod.core.administrator.publication import ConnectorPublication, NativeConnectorPublisher
from umbod.core.capabilities.tools.names import PublicToolNameConflictError
from umbod.core.configuration.exceptions import ConnectorConfigurationError
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorConflictError, DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationUnavailable
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import PersonalOAuthSetupRequired
from umbod.core.connectors.downstream_mcp.publishing import DownstreamConnectorPublisher
from umbod.core.publishing import ConnectorPublicationReader, PublishState
from umbod.core.responses import RetryAdvice
from umbod.mcp.elicitation import ConfirmationOperation, McpConfirmation
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected

from .confirmation import AdministratorConfirmation
from .operation_inputs import SetConnectorPublication
from .operation_results import InspectedConnector


_PUBLICATION_CONFIRMATION = ConfirmationOperation(
    tool_name="admin_apply",
    purpose="admin_connector_publication:v1",
    request_key="admin_connector_publication_approval",
    nonce_prefix="admin-connector-publication",
    consume_on_denial=True,
)


def _prompt(request: SetConnectorPublication) -> str:
    target = f"{request.connector.connector_kind} connector {json.dumps(request.connector.connector_id)}"
    if request.publication_state == "published":
        return f"Publish {target}? Users with existing permissions may gain access to enabled capabilities."
    return f"Unpublish {target}? This may interrupt users and integrations that depend on this connector."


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
    def __init__(
        self, access: AdministratorAccess, publishers: ConnectorPublishers, publishing: ConnectorPublicationReader,
        confirmation: McpConfirmation, membership_claim: str,
    ) -> None:
        self._publishers = publishers
        self._publishing = publishing
        self._confirmation = AdministratorConfirmation(access, confirmation, membership_claim)

    async def inspect(self, configuration: ConnectorConfigurableState) -> InspectedConnector:
        connector = configuration.connector
        diagnostic = await self._publishers.select(connector).assess(connector.connector_id)
        published = await self._publishing.is_published(connector.connector_id)
        return InspectedConnector(
            **configuration.model_dump(), publication_state="published" if published else "unpublished",
            can_publish=diagnostic == "ready", diagnostic=diagnostic,
        )

    async def confirm(
        self, principal: AdministratorPrincipal, request: SetConnectorPublication,
    ) -> AdministratorPrincipal | InputRequiredResult:
        return await self._confirmation.require(
            principal, request, operation=_PUBLICATION_CONFIRMATION, prompt=_prompt(request),
            error_prefix="connector_publication",
            denial="Publication changes require fresh, explicit human confirmation. No change was made.",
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
