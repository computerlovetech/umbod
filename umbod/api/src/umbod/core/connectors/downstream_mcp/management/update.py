from typing import Literal
from uuid import UUID

from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.capabilities.tools.names import PublicToolIdentity, PublicToolIdentitySource, PublicToolNameValidator
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorConflictError, DownstreamCredentialMissingError
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    CredentialState,
    NoAuthConnectorDefinition,
    NoAuthCredentialState,
    OAuthConnectorDefinition,
    OAuthCredentialState,
    PreparedCatalogConnector,
    RegistrationSource,
    StaticBearerConnectorDefinition,
    StaticTokenHeader,
    StaticBearerCredentialState,
    uses_personal_oauth,
)
from umbod.core.connectors.downstream_mcp.management.preparation import DownstreamConnectorPreparation
from umbod.core.connectors.downstream_mcp.management.queries import DownstreamConnectorQueries
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    DeleteCatalog,
    DeleteHealth,
    DownstreamConnectorUnitOfWork,
    KeepCatalog,
    KeepCredential,
    KeepHealth,
    PreserveActivation,
    PreservePublication,
    ReconcileActivation,
    ReplaceCatalog,
    ReplaceCredential,
    ReplaceDownstreamConnectorAggregate,

    ReplaceHealth,
    UnpublishConnector,
    ConnectorMetadataChanges,
    UpdateDownstreamConnectorMetadata,
)
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorIdQuery,
    CredentialFound,
    EncryptedCredentialStore,
    ToolCatalogFound,
)


class DownstreamConnectorUpdater:
    def __init__(
        self,
        credentials: EncryptedCredentialStore,
        publishing: ConnectorPublishingStore,
        unit_of_work: DownstreamConnectorUnitOfWork,
        preparation: DownstreamConnectorPreparation,
        queries: DownstreamConnectorQueries,
        tool_name_validator: PublicToolNameValidator,
        identity_source: PublicToolIdentitySource,
    ) -> None:
        self._credentials = credentials
        self._publishing = publishing
        self._unit_of_work = unit_of_work
        self._preparation = preparation
        self._queries = queries
        self._tool_name_validator = tool_name_validator
        self._identity_source = identity_source

    async def configure(
        self, connector_id: str, endpoint_url: str, *,
        authentication: Literal["none"] | StaticTokenHeader,
        replacement_token: str,
    ) -> ConnectorDefinition:
        generation = await self._unit_of_work.configuration_generation(connector_id)
        current = await self._queries.get(connector_id)
        metadata = dict(
            connector_id=current.connector_id,
            display_name=current.display_name,
            tool_name_prefix=current.tool_name_prefix,
            capability_description=current.capability_description,
            public_path=current.public_path,
            endpoint_url=endpoint_url,
        )
        definition = (
            NoAuthConnectorDefinition(**metadata)
            if authentication == "none"
            else StaticBearerConnectorDefinition(
                **metadata, header_type=authentication.header_type, custom_header_name=authentication.custom_header_name,
            )
        )
        return await self._update(current, definition, replacement_token, setup_id="standalone", generation=generation)

    async def update(
        self,
        current: ConnectorDefinition,
        definition: ConnectorDefinition,
        replacement_token: str,
        *,
        setup_id: RegistrationSource,
    ) -> ConnectorDefinition:
        return await self._update(current, definition, replacement_token, setup_id=setup_id, generation="unchecked")

    async def _update(
        self, current: ConnectorDefinition, definition: ConnectorDefinition, replacement_token: str, *,
        setup_id: RegistrationSource, generation: int | Literal["unchecked"],
    ) -> ConnectorDefinition:
        if uses_personal_oauth(current) or uses_personal_oauth(definition):
            raise ValueError("Personal OAuth configuration is not supported yet")
        if setup_id != "standalone":
            return await self._approve_setup(current, definition, replacement_token, setup_id)
        connection_changed = not self._same_connection(current, definition)
        if connection_changed and isinstance(definition, StaticBearerConnectorDefinition) and not replacement_token:
            raise DownstreamCredentialMissingError("A fresh bearer token is required when the endpoint or header changes")
        if (
            current.tool_name_prefix != definition.tool_name_prefix
            and await self._publishing.is_published(definition.connector_id)
        ):
            identities = await self._published_identities_with_candidate(definition)
            self._tool_name_validator.validate_unique(identities)
        if self._is_prefix_only_change(current, definition, replacement_token):
            return await self.update_metadata(
                definition.connector_id, {"tool_name_prefix": definition.tool_name_prefix}
            )
        query = ConnectorIdQuery(connector_id=definition.connector_id)
        existing = await self._credentials.get(query)
        if generation != "unchecked" and generation != await self._unit_of_work.configuration_generation(definition.connector_id):
            raise DownstreamConnectorConflictError(definition.connector_id)
        prepared, credential_mutation = await self._prepare_configuration(
            current,
            definition,
            existing,
            replacement_token,
        )
        definition = prepared.definition
        configuration_changed = bool(replacement_token) or not self._same_connection(current, definition)
        await self._replace(prepared, credential_mutation, configuration_changed, generation)
        return definition

    async def _approve_setup(
        self, current: ConnectorDefinition, definition: ConnectorDefinition, replacement_token: str, setup_id: UUID,
    ) -> ConnectorDefinition:
        definition = type(definition).model_validate(definition.model_dump())
        changed = bool(replacement_token) or not self._same_connection(current, definition)
        credential: KeepCredential | ReplaceCredential = KeepCredential()
        if changed:
            if isinstance(definition, NoAuthConnectorDefinition) and not replacement_token:
                credential = ReplaceCredential(credential=NoAuthCredentialState(connector_id=definition.connector_id))
            elif isinstance(definition, StaticBearerConnectorDefinition) and replacement_token:
                credential = ReplaceCredential(credential=StaticBearerCredentialState(
                    connector_id=definition.connector_id, bearer_token=replacement_token,
                ))
            else:
                raise ValueError("A fresh bearer token is required for static authentication")
        await self._unit_of_work.replace(ReplaceDownstreamConnectorAggregate(
            setup_id=setup_id,
            native_identities=await self._identity_source.identities(),
            definition=definition,
            credential=credential,
            catalog=DeleteCatalog() if changed else KeepCatalog(),
            health=DeleteHealth() if changed else KeepHealth(),
            activation=PreserveActivation(),
            publication=UnpublishConnector() if changed else PreservePublication(),
        ))
        return definition

    def _same_connection(self, current: ConnectorDefinition, definition: ConnectorDefinition) -> bool:
        return (
            current.endpoint_url == definition.endpoint_url
            and current.auth_type == definition.auth_type
            and self._header_configuration(current) == self._header_configuration(definition)
        )

    @staticmethod
    def _header_configuration(definition: ConnectorDefinition) -> tuple[str, str | None]:
        if isinstance(definition, StaticBearerConnectorDefinition):
            return definition.header_type, definition.custom_header_name
        return "bearer", None

    @staticmethod
    def _is_prefix_only_change(
        current: ConnectorDefinition, definition: ConnectorDefinition, replacement_token: str
    ) -> bool:
        return (
            not replacement_token
            and current.tool_name_prefix != definition.tool_name_prefix
            and current.model_copy(update={"tool_name_prefix": definition.tool_name_prefix})
            == definition
        )

    async def update_metadata(
        self, connector_id: str, changes: ConnectorMetadataChanges
    ) -> ConnectorDefinition:
        return await self._unit_of_work.update_metadata(
            UpdateDownstreamConnectorMetadata(
                connector_id=connector_id,
                changes=changes,
                native_identities=await self._identity_source.identities(),
            )
        )

    async def _published_identities_with_candidate(
        self, candidate: ConnectorDefinition
    ) -> tuple[PublicToolIdentity, ...]:
        identities = list(await self._identity_source.identities())
        for published in (await self._queries.list()).definitions:
            if not await self._publishing.is_published(published.connector_id):
                continue
            catalog = await self._queries.catalog(published.connector_id)
            if not isinstance(catalog, ToolCatalogFound):
                continue
            prefix = (
                candidate.tool_name_prefix
                if published.connector_id == candidate.connector_id
                else published.tool_name_prefix
            )
            identities.extend(
                PublicToolIdentity(
                    connector_id=tool.identity.connector_id,
                    tool_name_prefix=prefix,
                    operation_name=tool.identity.downstream_name,
                )
                for tool in catalog.snapshot.tools
            )
        return tuple(identities)

    async def _prepare_configuration(
        self,
        current: ConnectorDefinition,
        definition: ConnectorDefinition,
        existing: object,
        replacement_token: str,
    ) -> tuple[
        PreparedCatalogConnector,
        ReplaceCredential,
    ]:
        credential = self._resolve_credential(current, definition, existing, replacement_token)
        self._validate_pair(definition, credential)
        prepared = await self._preparation.prepare_update(definition, credential)
        return prepared, ReplaceCredential(credential=prepared.credential)

    async def _replace(
        self,
        prepared: PreparedCatalogConnector,
        credential_mutation: ReplaceCredential,
        configuration_changed: bool,
        generation: int | Literal["unchecked"],
    ) -> None:
        catalog_mutation = ReplaceCatalog(snapshot=prepared.snapshot)
        health_mutation = ReplaceHealth(health=prepared.health)
        activation_mutation = ReconcileActivation(
            operation_names=tuple(
                tool.identity.downstream_name for tool in prepared.snapshot.tools
            )
        )
        aggregate = ReplaceDownstreamConnectorAggregate(
            expected_generation=generation,
            native_identities=await self._identity_source.identities(),
            definition=prepared.definition,
            credential=credential_mutation,
            catalog=catalog_mutation,
            health=health_mutation,
            activation=activation_mutation if configuration_changed else PreserveActivation(),
            publication=UnpublishConnector() if configuration_changed else PreservePublication(),
        )

        await self._unit_of_work.replace(aggregate)

    def _resolve_credential(
        self,
        current: ConnectorDefinition,
        definition: ConnectorDefinition,
        existing: object,
        replacement_token: str,
    ) -> CredentialState:
        if isinstance(definition, NoAuthConnectorDefinition):
            return NoAuthCredentialState(connector_id=definition.connector_id)
        if isinstance(definition, OAuthConnectorDefinition):
            if (replacement_token or current.endpoint_url != definition.endpoint_url
                or not isinstance(existing, CredentialFound)
                or not isinstance(existing.credential, OAuthCredentialState)):
                raise ValueError("Sign in again before changing an OAuth connection's server.")
            return existing.credential
        if replacement_token:
            return StaticBearerCredentialState(
                connector_id=definition.connector_id, bearer_token=replacement_token
            )
        if (
            not isinstance(current, StaticBearerConnectorDefinition)
            or not isinstance(existing, CredentialFound)
            or not isinstance(existing.credential, StaticBearerCredentialState)
        ):
            raise ValueError("bearer token is required")
        return existing.credential

    def _validate_pair(self, definition: ConnectorDefinition, credential: CredentialState) -> None:
        if (
            definition.connector_id != credential.connector_id
            or definition.auth_type != credential.auth_type
        ):
            raise ValueError("connector authentication configuration does not match credential")
