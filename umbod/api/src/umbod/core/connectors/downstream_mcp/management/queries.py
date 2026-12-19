from typing import Literal

from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth_storage import AuthorizationDocument
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import PersonalOAuthSetupQuery, PersonalOAuthSetupStore, SetupValidated
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    NoAuthConnectorDefinition,
    OAuthCredentialState,
    StaticBearerCredentialState,
    uses_personal_oauth,
)
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorDefinitionList,
    ConnectorDefinitionMissing,
    ConnectorDefinitionStore,
    ConnectorHealthFound,
    ConnectorHealthMissing,
    ConnectorHealthStore,
    ConnectorIdQuery,
    CredentialFound,
    CredentialMissing,
    EncryptedCredentialStore,
    ToolCatalogFound,
    ToolCatalogMissing,
    ToolCatalogStore,
)
from umbod.core.publishing import ConnectorPublishingStore

from .inventory import DownstreamConnectorInventoryItem


Readiness = Literal[
    "not_required", "configured", "credential_required", "authorized", "authorization_required",
    "per_user", "setup_required", "unknown",
]


class DownstreamConnectorQueries:
    def __init__(
        self,
        definitions: ConnectorDefinitionStore,
        credentials: EncryptedCredentialStore,
        catalogs: ToolCatalogStore,
        health: ConnectorHealthStore,
        publishing: ConnectorPublishingStore,
    ) -> None:
        self._definitions = definitions
        self._credentials = credentials
        self._catalogs = catalogs
        self._health = health
        self._publishing = publishing

    async def list(self) -> ConnectorDefinitionList:
        return await self._definitions.list()

    async def get(self, connector_id: str) -> ConnectorDefinition:
        result = await self._definitions.get(ConnectorIdQuery(connector_id=connector_id))
        if isinstance(result, ConnectorDefinitionMissing):
            raise DownstreamConnectorNotFoundError(connector_id)
        return result.definition

    async def inventory_item(self, definition: ConnectorDefinition) -> DownstreamConnectorInventoryItem:
        query = ConnectorIdQuery(connector_id=definition.connector_id)
        catalog = await self._catalogs.get(query)
        return DownstreamConnectorInventoryItem(
            definition=definition,
            icon_url=catalog.snapshot.first_server_icon_url if isinstance(catalog, ToolCatalogFound) else "",
            health=await self._health.get(query),
            published=await self._publishing.is_published(definition.connector_id),
        )

    async def credential_configured(self, definition: ConnectorDefinition) -> bool:
        return isinstance(await self._shared_credential(definition), CredentialFound)

    async def _shared_credential(self, definition: ConnectorDefinition) -> CredentialFound | CredentialMissing:
        if isinstance(definition, NoAuthConnectorDefinition) or uses_personal_oauth(definition):
            return CredentialMissing(connector_id=definition.connector_id)
        return await self._credentials.get(ConnectorIdQuery(connector_id=definition.connector_id))

    async def authentication_readiness(
        self, definition: ConnectorDefinition, personal_setup: PersonalOAuthSetupStore, redirect_uri: str,
    ) -> Readiness:
        if isinstance(definition, NoAuthConnectorDefinition):
            return "not_required"
        if uses_personal_oauth(definition):
            setup = await personal_setup.get(PersonalOAuthSetupQuery(
                connector_id=definition.connector_id, redirect_uri=redirect_uri,
            ))
            return "per_user" if isinstance(setup.state, SetupValidated) else "setup_required"
        saved = await self._shared_credential(definition)
        if isinstance(saved, CredentialMissing):
            return "credential_required" if definition.auth_type == "static_bearer" else "authorization_required"
        credential = saved.credential
        if credential.connector_id != definition.connector_id or credential.auth_type != definition.auth_type:
            return "unknown"
        if isinstance(credential, StaticBearerCredentialState):
            return "configured"
        if isinstance(credential, OAuthCredentialState):
            document = AuthorizationDocument.for_endpoint(credential.authorization, definition.endpoint_url)
            if document is not None:
                return "authorized" if document.has_authorization else "authorization_required"
        return "unknown"

    async def catalog(self, connector_id: str) -> ToolCatalogFound | ToolCatalogMissing:
        await self.get(connector_id)
        return await self._catalogs.get(ConnectorIdQuery(connector_id=connector_id))

    async def health(self, connector_id: str) -> ConnectorHealthFound | ConnectorHealthMissing:
        await self.get(connector_id)
        return await self._health.get(ConnectorIdQuery(connector_id=connector_id))
