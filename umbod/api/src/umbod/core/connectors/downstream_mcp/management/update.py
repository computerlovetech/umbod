from typing import Literal

from umbod.core.connectors.configuration_submission import submit_configuration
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
    CredentialMissing,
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
        changes: ConnectorMetadataChanges,
    ) -> ConnectorDefinition:
        generation = await self._unit_of_work.configuration_generation(connector_id)
        current = await self._queries.get(connector_id)
        metadata = dict(
            connector_id=current.connector_id,
            display_name=changes.get("display_name", current.display_name),
            tool_name_prefix=changes.get("tool_name_prefix", current.tool_name_prefix),
            capability_description=changes.get("capability_description", current.capability_description),
            public_path=changes.get("public_path", current.public_path),
            endpoint_url=endpoint_url,
        )
        definition = (
            NoAuthConnectorDefinition(**metadata)
            if authentication == "none"
            else StaticBearerConnectorDefinition(
                **metadata, header_type=authentication.header_type, custom_header_name=authentication.custom_header_name,
            )
        )
        return await self._update(current, definition, replacement_token, setup_id="standalone", generation=generation, review_version=0)

    async def update(
        self,
        current: ConnectorDefinition,
        definition: ConnectorDefinition,
        replacement_token: str,
        *,
        setup_id: RegistrationSource,
        review_version: int,
    ) -> ConnectorDefinition:
        generation = await self._unit_of_work.configuration_generation(current.connector_id)
        if setup_id == "standalone" and await self._queries.get(current.connector_id) != current:
            raise DownstreamConnectorConflictError(current.connector_id)
        return await self._update(
            current, definition, replacement_token, setup_id=setup_id, generation=generation, review_version=review_version,
        )

    async def _update(
        self, current: ConnectorDefinition, definition: ConnectorDefinition, replacement_token: str, *,
        setup_id: RegistrationSource, generation: int, review_version: int,
    ) -> ConnectorDefinition:
        if uses_personal_oauth(current) or uses_personal_oauth(definition):
            raise ValueError("Personal OAuth configuration is not supported yet")
        if current.connector_id != definition.connector_id:
            raise DownstreamConnectorConflictError(current.connector_id)
        definition = type(definition).model_validate(definition.model_dump())
        changed = bool(replacement_token) or not self._same_connection(current, definition)
        if changed and isinstance(definition, StaticBearerConnectorDefinition) and not replacement_token:
            raise DownstreamCredentialMissingError("A fresh bearer token is required when the endpoint or header changes")
        if setup_id != "standalone" and not changed:
            await self._unit_of_work.replace(ReplaceDownstreamConnectorAggregate(
                setup_id=setup_id,
                review_version=review_version,
                expected_generation=generation,
                native_identities=await self._identity_source.identities(),
                definition=definition,
                credential=KeepCredential(),
                catalog=KeepCatalog(),
                health=KeepHealth(),
                activation=PreserveActivation(),
                publication=PreservePublication(),
            ))
            return definition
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

        async def prepare() -> CredentialState:
            existing = await self._credentials.get(ConnectorIdQuery(connector_id=definition.connector_id))
            credential = self._resolve_credential(current, definition, existing, replacement_token)
            if setup_id == "standalone":
                latest = await self._unit_of_work.configuration_generation(definition.connector_id)
            else:
                latest = await self._unit_of_work.setup_generation(setup_id, definition, changed, review_version)
            if latest != generation:
                raise DownstreamConnectorConflictError(definition.connector_id)
            return credential

        async def validate(credential: CredentialState) -> PreparedCatalogConnector:
            return await self._preparation.prepare_update(definition, credential)

        async def commit(prepared: PreparedCatalogConnector) -> ConnectorDefinition:
            connection_changed = changed or not self._same_connection(current, prepared.definition)
            await self._replace(prepared, connection_changed, generation, setup_id, review_version)
            return prepared.definition

        return await submit_configuration(prepare=prepare, validate=validate, commit=commit)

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

    async def _replace(
        self,
        prepared: PreparedCatalogConnector,
        configuration_changed: bool,
        generation: int,
        setup_id: RegistrationSource,
        review_version: int,
    ) -> None:
        catalog_mutation = ReplaceCatalog(snapshot=prepared.snapshot)
        health_mutation = ReplaceHealth(health=prepared.health)
        activation_mutation = ReconcileActivation(
            operation_names=tuple(
                tool.identity.downstream_name for tool in prepared.snapshot.tools
            )
        )
        aggregate = ReplaceDownstreamConnectorAggregate(
            setup_id=setup_id,
            review_version=review_version,
            expected_generation=generation,
            native_identities=await self._identity_source.identities(),
            definition=prepared.definition,
            credential=ReplaceCredential(credential=prepared.credential),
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
        existing: CredentialFound | CredentialMissing,
        replacement_token: str,
    ) -> CredentialState:
        if isinstance(definition, NoAuthConnectorDefinition):
            if replacement_token:
                raise ValueError("Unexpected credential")
            return NoAuthCredentialState(connector_id=definition.connector_id)
        if isinstance(definition, OAuthConnectorDefinition):
            if (replacement_token or not isinstance(current, OAuthConnectorDefinition) or current.endpoint_url != definition.endpoint_url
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
            raise DownstreamCredentialMissingError("bearer token is required")
        return existing.credential
