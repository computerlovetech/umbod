from umbod.core.connectors.configuration_submission import submit_configuration
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupConflict
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewedRegistration
from umbod.core.identity import ConnectorIdentity
from umbod.core.connectors.downstream_mcp.errors import (
    DownstreamConnectorConflictError,
    DownstreamPublicPathConflictError,
)
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    CredentialState,
    CreateConnectorDefinition,
    CreatePersonalOAuthConnectorDefinition,
    OAuthConnectorDefinition,
    PreparedCatalogConnector,
    RegistrationSource,
)
from umbod.core.connectors.downstream_mcp.management.ports import (
    ConnectorIdentityAvailability,
    DownstreamConnectorIdGenerator,
)
from umbod.core.connectors.downstream_mcp.management.preparation import DownstreamConnectorPreparation
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    CreateDownstreamConnectorAggregate,
    CreatePersonalOAuthConnectorAggregate,
    DeleteCatalog,
    DeleteCredential,
    DeleteHealth,
    DeletePublication,
    DownstreamConnectorUnitOfWork,
    PreservePublication,
    ReconcileActivation,
    ReplaceCatalog,
    ReplaceCredential,
    ReplaceHealth,
)
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorDefinitionFound,
    ConnectorDefinitionMissing,
    ConnectorDefinitionStore,
    ConnectorIdQuery,
    PublicPathQuery,
)


class DownstreamConnectorCreator:
    def __init__(
        self,
        definitions: ConnectorDefinitionStore,
        ids: DownstreamConnectorIdGenerator,
        identities: ConnectorIdentityAvailability,
        preparation: DownstreamConnectorPreparation,
        unit_of_work: DownstreamConnectorUnitOfWork,
    ) -> None:
        self._definitions = definitions
        self._ids = ids
        self._identities = identities
        self._preparation = preparation
        self._unit_of_work = unit_of_work

    async def create(self, request: CreateConnectorDefinition) -> ConnectorDefinition:
        if isinstance(request.registration_source, ReviewedRegistration):
            raise DownstreamSetupConflict

        async def prepare() -> tuple[ConnectorDefinition, CredentialState]:
            connector_id = self._ids.new_id()
            await self._ensure_identity_available(connector_id)
            candidate = self._preparation.create_candidate(connector_id, request)
            await self._ensure_public_path_available(candidate[0])
            return candidate

        async def validate(candidate: tuple[ConnectorDefinition, CredentialState]) -> PreparedCatalogConnector:
            return await self._preparation.prepare_update(*candidate)

        async def commit(prepared: PreparedCatalogConnector) -> ConnectorDefinition:
            await self._unit_of_work.create(self._aggregate(prepared, request.registration_source))
            return prepared.definition

        return await submit_configuration(prepare=prepare, validate=validate, commit=commit)

    async def create_personal_oauth(
        self, request: CreatePersonalOAuthConnectorDefinition
    ) -> tuple[OAuthConnectorDefinition, str]:
        connector_id = self._ids.new_id()
        await self._ensure_identity_available(connector_id)
        definition = OAuthConnectorDefinition(connector_id=connector_id, **request.model_dump(exclude={"oauth_configuration"}))
        await self._ensure_public_path_available(definition)
        revision = await self._unit_of_work.create_personal_oauth(
            CreatePersonalOAuthConnectorAggregate(
                configuration=request.oauth_configuration,
                aggregate=CreateDownstreamConnectorAggregate(
                    registration_source=request.registration_source,
                    definition=definition,
                    credential=DeleteCredential(),
                    catalog=DeleteCatalog(),
                    health=DeleteHealth(),
                    activation=ReconcileActivation(operation_names=()),
                    publication=DeletePublication(),
                ),
            )
        )
        return definition, revision

    async def _ensure_identity_available(self, connector_id: str) -> None:
        await self._identities.ensure_available(
            ConnectorIdentity(connector_id=connector_id, connector_type="downstream_mcp")
        )
        result = await self._definitions.get(ConnectorIdQuery(connector_id=connector_id))
        if not isinstance(result, ConnectorDefinitionMissing):
            raise DownstreamConnectorConflictError(connector_id)

    async def _ensure_public_path_available(self, definition: ConnectorDefinition) -> None:
        result = await self._definitions.get_by_public_path(
            PublicPathQuery(public_path=definition.public_path)
        )
        if isinstance(result, ConnectorDefinitionFound):
            raise DownstreamPublicPathConflictError(definition.public_path)

    @staticmethod
    def _aggregate(prepared: PreparedCatalogConnector, registration_source: RegistrationSource) -> CreateDownstreamConnectorAggregate:
        operation_names = tuple(tool.identity.downstream_name for tool in prepared.snapshot.tools)
        return CreateDownstreamConnectorAggregate(
            registration_source=registration_source,
            definition=prepared.definition,
            credential=ReplaceCredential(credential=prepared.credential),
            catalog=ReplaceCatalog(snapshot=prepared.snapshot),
            health=ReplaceHealth(health=prepared.health),
            activation=ReconcileActivation(operation_names=operation_names),
            publication=PreservePublication(),
        )
