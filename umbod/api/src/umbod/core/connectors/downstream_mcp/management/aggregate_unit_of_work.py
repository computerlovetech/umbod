from umbod.core.connectors.downstream_mcp.stores.discovery_generation import advance_discovery_generation, discovery_generation
from umbod.core.connectors.downstream_mcp.management.discovery_admission import catalog_revision
from umbod.core.connectors.downstream_mcp.models import DiscoveryAdmission, MissingCatalogRevision, PresentCatalogRevision
from umbod.core.connectors.downstream_mcp.errors import ObsoleteDownstreamCatalogError
from umbod.core.publishing.events import connector_publication_changed_event
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from collections.abc import Awaitable, Callable

from ..stores.personal.connections.discovery_schema import PERSONAL_DISCOVERY_TABLE, PERSONAL_DISCOVERY_CONNECTOR_ID

from ..stores.personal.oauth.refresh_schema import PERSONAL_REFRESH_TABLE, PERSONAL_REFRESH_CONNECTOR_ID
from ..stores.personal.connections.authorization_health_schema import PERSONAL_AUTHORIZATION_REJECTION_TABLE, PERSONAL_AUTHORIZATION_REJECTION_CONNECTOR_ID
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from ..stores.personal.tools.schema import PERSONAL_TOOL_CATALOGUE_TABLE, PERSONAL_TOOL_CATALOGUE_CONNECTOR_ID
from ..stores.personal.tools.schema import PERSONAL_TOOL_POLICY_TABLE, PERSONAL_TOOL_POLICY_CONNECTOR_ID, PERSONAL_TOOL_OBSERVATION_TABLE, PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID

from umbod.core.connectors.downstream_mcp.models import uses_personal_oauth
from umbod.core.connectors.downstream_mcp import setup
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewedRegistration
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationUnavailable
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.configurations import install_personal_oauth_configuration, load_personal_oauth_configuration
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.setup import require_current_setup
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.setup_schema import PERSONAL_OAUTH_SETUP_TABLE, PERSONAL_OAUTH_SETUP_CONNECTOR_ID
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.application_schema import PERSONAL_OAUTH_APPLICATION_TABLE, PERSONAL_OAUTH_APPLICATION_CONNECTOR_ID
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.configuration_schema import PERSONAL_OAUTH_CONFIGURATION_TABLE, PERSONAL_OAUTH_CONFIGURATION_CONNECTOR_ID

from umbod.core.connectors.downstream_mcp.stores.personal.oauth.schema import PERSONAL_OAUTH_ATTEMPT_TABLE, PERSONAL_OAUTH_ATTEMPT_CONNECTOR_ID
from datetime import UTC, datetime

from pydantic import TypeAdapter

from umbod.core.configuration.persistence import TextCipher
from umbod.core.capabilities.descriptions.stores.schema import (
    CAPABILITY_DESCRIPTION_OVERRIDE_CONNECTOR_ID,
    CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
)
from umbod.core.system_settings.target_exposure import remove_connector_target_exposures
from umbod.core.invocation.policy_store import connector_policy_revisions
from umbod.core.permissions.stores.connector_grants import has_connector_grants
from umbod.core.system_settings.store import read_settings_in_session
from umbod.core.publishing.stores.schema import (
    PUBLICATION_STATE_CONNECTOR_ID,
    PUBLICATION_STATE_TABLE,
    PublicationStateKey,
    PublicationStateRecord,
)
from umbod.core.capabilities.tools.names import PublicToolIdentity, PublicToolNameValidator
from umbod.core.activation.stores.service import SessionActivationReader
from umbod.core.activation.stores.schema import (
    CAPABILITY_ACTIVATION_STATE_CAPABILITY_KEY,
    CAPABILITY_ACTIVATION_STATE_CAPABILITY_KIND,
    CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID,
    CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND,
    CAPABILITY_ACTIVATION_STATE_TABLE,
)
from umbod.core.connectors.downstream_mcp.errors import (
    DiscoveryDefinitionMissingError,
    DownstreamConnectorConflictError,
    DownstreamConnectorNotFoundError,
    DownstreamConnectorUnavailableError,
    DownstreamPublicPathConflictError,
    PersonalDiscoveryUnavailableError,
)
from umbod.core.connectors.downstream_mcp.models import ConnectorDefinition, ConnectorHealth, ToolCatalogSnapshot
from umbod.core.connectors.downstream_mcp.stores.catalogs import find_catalog_record, replace_catalog
from umbod.core.connectors.downstream_mcp.stores.credentials import save_credential, find_credential_record
from umbod.core.connectors.downstream_mcp.stores.ports import (
    CONNECTOR_DEFINITION_ADAPTER,
    CREDENTIAL_STATE_ADAPTER,
    ReplaceToolCatalog,
    SaveCredential,
)
from umbod.core.connectors.downstream_mcp.stores.schema import (
    PERSONAL_CONNECTION_CONNECTOR_ID,
    PERSONAL_CONNECTION_TABLE,
    CONNECTOR_CREDENTIAL_CONNECTOR_ID,
    CONNECTOR_CREDENTIAL_TABLE,
    CONNECTOR_DEFINITION_CONNECTOR_ID,
    CONNECTOR_DEFINITION_PUBLIC_PATH,
    CONNECTOR_DEFINITION_TABLE,
    CONNECTOR_HEALTH_CONNECTOR_ID,
    CONNECTOR_HEALTH_TABLE,
    TOOL_CATALOG_CONNECTOR_ID,
    TOOL_CATALOG_TABLE,
    ConnectorDefinitionKey,
    ConnectorDefinitionRecord,
    ConnectorHealthKey,
    ConnectorHealthRecord,
)
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    ApplyDiscoveredCatalog,
    CreateDownstreamConnectorAggregate,
    CreatePersonalOAuthConnectorAggregate,
    DeleteCatalog,
    DeleteCredential,
    DeleteDownstreamConnectorAggregate,
    DeleteHealth,
    DeletePublication,
    DownstreamConnectorMutationFault,
    InvalidateDownstreamConnectorAggregate,
    KeepCatalog,
    KeepCredential,
    KeepHealth,
    PreserveActivation,
    PreservePublication,
    PublishDownstreamConnectorAggregate,
    ReplaceCatalog,
    ReplaceCredential,
    ReplaceDownstreamConnectorAggregate,

    ReplaceHealth,
    UnpublishConnector,
    UpdateDownstreamConnectorMetadata,
)
from umbod.core.invocation import (
    delete_connector_invocation_policies,
)
from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    NoFilter,
    Not,
    OneOf,
    Query,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

Clock = Callable[[], datetime]
AggregateReplacement = CreateDownstreamConnectorAggregate | ReplaceDownstreamConnectorAggregate
_HEALTH_ADAPTER = TypeAdapter(ConnectorHealth)


@dataclass(frozen=True)
class MutationContext:
    cipher: TextCipher
    fault: DownstreamConnectorMutationFault
    clock: Clock


async def _publication(
    session: DatabaseSession, connector_id: str
) -> PublicationStateRecord | None:
    return await session.find_one(
        PUBLICATION_STATE_TABLE,
        Query(
            filter=Equals(PUBLICATION_STATE_CONNECTOR_ID, connector_id),
            projection=AllFields(),
            ordering=Unordered(),
        ),
    )


async def _delete_catalog(session: DatabaseSession, connector_id: str) -> None:
    await session.delete(
        TOOL_CATALOG_TABLE, DeleteQuery(Equals(TOOL_CATALOG_CONNECTOR_ID, connector_id))
    )


async def _write_health(
    session: DatabaseSession,
    health: ConnectorHealth,
    fault: DownstreamConnectorMutationFault,
) -> None:
    validated = _HEALTH_ADAPTER.validate_python(health)
    fault("health")
    await session.upsert(
        CONNECTOR_HEALTH_TABLE,
        UpsertCommand(
            key=ConnectorHealthKey(connector_id=validated.connector_id),
            row=ConnectorHealthRecord(
                connector_id=validated.connector_id,
                document=validated.model_dump(mode="json"),
            ),
        ),
    )


async def _reconcile_activation(
    session: DatabaseSession,
    connector_id: str,
    names: tuple[str, ...],
    fault: DownstreamConnectorMutationFault,
    capability_kind: str,
) -> None:
    fault("activation")
    predicate = AllOf(
        (
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND, "downstream_mcp"),
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID, connector_id),
            Equals(CAPABILITY_ACTIVATION_STATE_CAPABILITY_KIND, capability_kind),
        )
    )
    if names:
        predicate = AllOf(
            (predicate, Not(OneOf(CAPABILITY_ACTIVATION_STATE_CAPABILITY_KEY, names)))
        )
    await session.delete(CAPABILITY_ACTIVATION_STATE_TABLE, DeleteQuery(predicate))


async def _unpublish(
    session: DatabaseSession,
    connector_id: str,
    fault: DownstreamConnectorMutationFault,
    clock: Clock,
) -> None:
    fault("publication")
    current = await _publication(session, connector_id)
    if current is None:
        return
    await session.upsert(
        PUBLICATION_STATE_TABLE,
        UpsertCommand(
            key=PublicationStateKey(connector_id=connector_id),
            row=PublicationStateRecord(
                connector_id=connector_id,
                published=False,
                previously_published=current.published or current.previously_published,
                revision=current.revision + 1,
                updated_at=clock().isoformat(),
            ),
        ),
    )


async def _has_orphan_configuration(session: DatabaseSession, connector_id: str) -> bool:
    for table, field in (
        (CAPABILITY_DESCRIPTION_OVERRIDE_TABLE, CAPABILITY_DESCRIPTION_OVERRIDE_CONNECTOR_ID),
        (PERSONAL_CONNECTION_TABLE, PERSONAL_CONNECTION_CONNECTOR_ID),
        (PERSONAL_TOOL_POLICY_TABLE, PERSONAL_TOOL_POLICY_CONNECTOR_ID),
        (PERSONAL_OAUTH_CONFIGURATION_TABLE, PERSONAL_OAUTH_CONFIGURATION_CONNECTOR_ID),
    ):
        if await session.find_one(table, Query(Equals(field, connector_id), AllFields(), Unordered(), limit=1)) is not None:
            return True
    activation = await session.find_one(
        CAPABILITY_ACTIVATION_STATE_TABLE,
        Query(AllOf((
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND, "downstream_mcp"),
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID, connector_id),
        )), AllFields(), Unordered(), limit=1),
    )
    return activation is not None or bool(await connector_policy_revisions(session, "downstream_mcp", connector_id))


async def _require_identity_ownership(session: DatabaseSession, command: AggregateReplacement) -> None:
    connector_id = command.definition.connector_id
    current = await session.find_one(
        CONNECTOR_DEFINITION_TABLE,
        Query(Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, connector_id), AllFields(), Unordered()),
    )
    if isinstance(command, ReplaceDownstreamConnectorAggregate):
        if current is None:
            raise DownstreamConnectorNotFoundError(connector_id)
        return
    if current is not None or await _publication(session, connector_id) is not None:
        raise DownstreamConnectorConflictError(connector_id)
    if f"connector:{connector_id}" in (await read_settings_in_session(session)).provider_exposure:
        raise DownstreamConnectorConflictError(connector_id)
    if await _has_orphan_configuration(session, connector_id):
        raise DownstreamConnectorConflictError(connector_id)
    if await has_connector_grants(session, connector_id):
        raise DownstreamConnectorConflictError(connector_id)


async def _replace_definition(
    session: DatabaseSession,
    command: AggregateReplacement,
    fault: DownstreamConnectorMutationFault,
) -> None:
    await _require_identity_ownership(session, command)
    definition = command.definition
    owner = await session.find_one(
        CONNECTOR_DEFINITION_TABLE,
        Query(Equals(CONNECTOR_DEFINITION_PUBLIC_PATH, definition.public_path), AllFields(), Unordered()),
    )
    if owner is not None and owner.connector_id != definition.connector_id:
        raise DownstreamPublicPathConflictError(definition.public_path)
    fault("definition")
    await session.upsert(
        CONNECTOR_DEFINITION_TABLE,
        UpsertCommand(
            key=ConnectorDefinitionKey(connector_id=definition.connector_id),
            row=ConnectorDefinitionRecord(
                connector_id=definition.connector_id,
                document=definition.model_dump(mode="json"),
                public_path=definition.public_path,
                capability_description=definition.capability_description,
            ),
        ),
    )


async def _replace_credential(
    session: DatabaseSession,
    command: AggregateReplacement,
    cipher: TextCipher,
    fault: DownstreamConnectorMutationFault,
) -> None:
    if isinstance(command.credential, KeepCredential):
        return
    fault("credential")
    if isinstance(command.credential, ReplaceCredential):
        await save_credential(
            session,
            CONNECTOR_CREDENTIAL_TABLE,
            cipher,
            SaveCredential(credential=command.credential.credential),
        )
    elif isinstance(command.credential, DeleteCredential):
        await session.delete(
            CONNECTOR_CREDENTIAL_TABLE,
            DeleteQuery(
                Equals(CONNECTOR_CREDENTIAL_CONNECTOR_ID, command.definition.connector_id)
            ),
        )


async def _replace_catalog(
    session: DatabaseSession,
    command: AggregateReplacement,
    fault: DownstreamConnectorMutationFault,
) -> None:
    if isinstance(command.catalog, KeepCatalog):
        return
    fault("catalog")
    if isinstance(command.catalog, ReplaceCatalog):
        await replace_catalog(
            session,
            TOOL_CATALOG_TABLE,
            ReplaceToolCatalog(snapshot=command.catalog.snapshot),
        )
    elif isinstance(command.catalog, DeleteCatalog):
        await _delete_catalog(session, command.definition.connector_id)


async def _replace_health(
    session: DatabaseSession,
    command: AggregateReplacement,
    fault: DownstreamConnectorMutationFault,
) -> None:
    if isinstance(command.health, ReplaceHealth):
        await _write_health(session, command.health.health, fault)
    elif isinstance(command.health, DeleteHealth):
        fault("health")
        await session.delete(
            CONNECTOR_HEALTH_TABLE,
            DeleteQuery(
                Equals(CONNECTOR_HEALTH_CONNECTOR_ID, command.definition.connector_id)
            ),
        )


async def _replace_activation(
    session: DatabaseSession,
    command: AggregateReplacement,
    fault: DownstreamConnectorMutationFault,
) -> None:
    if not isinstance(command.activation, PreserveActivation):
        await _reconcile_activation(
            session,
            command.definition.connector_id,
            command.activation.operation_names,
            fault,
            "tool",
        )


async def _replace_publication(
    session: DatabaseSession,
    command: AggregateReplacement,
    fault: DownstreamConnectorMutationFault,
    clock: Clock,
) -> None:
    if isinstance(command.publication, UnpublishConnector):
        await _unpublish(session, command.definition.connector_id, fault, clock)
    elif isinstance(command.publication, DeletePublication):
        fault("publication")
        await session.delete(
            PUBLICATION_STATE_TABLE,
            DeleteQuery(
                Equals(PUBLICATION_STATE_CONNECTOR_ID, command.definition.connector_id)
            ),
        )


def _setup_credential_replaced(command: ReplaceDownstreamConnectorAggregate) -> bool:
    if isinstance(command.credential, KeepCredential):
        return False
    if isinstance(command.credential, ReplaceCredential):
        state = command.credential.credential
        if state.connector_id == command.definition.connector_id and state.auth_type == command.definition.auth_type:
            return True
    raise setup.DownstreamSetupConflict


async def _replace(
    session: DatabaseSession,
    command: AggregateReplacement,
    context: MutationContext,
) -> None:
    if isinstance(command, ReplaceDownstreamConnectorAggregate) and command.setup_id != "standalone":
        await setup.register_update_in_session(
            session, command.setup_id, command.definition, _setup_credential_replaced(command),
            command.review_version, context.clock,
        )
    await _replace_definition(session, command, context.fault)
    await _replace_credential(session, command, context.cipher, context.fault)
    await _replace_catalog(session, command, context.fault)
    if not isinstance(command.health, KeepHealth):
        await _replace_health(session, command, context.fault)
    await _replace_activation(session, command, context.fault)
    if isinstance(command, ReplaceDownstreamConnectorAggregate):
        await _validate_published_namespace(session, frozenset())
    if not isinstance(command.publication, PreservePublication):
        await _replace_publication(session, command, context.fault, context.clock)


async def _validate_published_namespace(
    session: DatabaseSession, candidates: frozenset[str]
) -> None:
    identities: list[PublicToolIdentity] = []
    definitions = await session.find_many(
        CONNECTOR_DEFINITION_TABLE,
        Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered()),
    )
    for record in definitions:
        publication = await _publication(session, record.connector_id)
        if record.connector_id not in candidates and (publication is None or not publication.published):
            continue
        catalog = await find_catalog_record(session, TOOL_CATALOG_TABLE, record.connector_id)
        if catalog is None:
            continue
        definition = CONNECTOR_DEFINITION_ADAPTER.validate_python(record.document)
        snapshot = ToolCatalogSnapshot.model_validate(catalog.snapshot)
        identities.extend(
            PublicToolIdentity(
                connector_id=record.connector_id,
                tool_name_prefix=definition.tool_name_prefix,
                operation_name=tool.identity.downstream_name,
            )
            for tool in snapshot.tools
        )
    PublicToolNameValidator().validate_unique(tuple(identities))


async def _publication_revision(
    session: DatabaseSession,
    command: PublishDownstreamConnectorAggregate,
    cipher: TextCipher,
) -> int | Literal["already_published"]:
    row = await session.find_one(
        CONNECTOR_DEFINITION_TABLE,
        Query(filter=Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, command.connector_id), projection=AllFields(), ordering=Unordered()),
    )
    if row is None:
        raise DownstreamConnectorNotFoundError(command.connector_id)
    definition = CONNECTOR_DEFINITION_ADAPTER.validate_python(row.document)
    if uses_personal_oauth(definition):
        configuration = await load_personal_oauth_configuration(session, cipher, command.connector_id)
        await require_current_setup(session, definition, configuration.policy.revision, command.personal_oauth_redirect_uri)
    current = await _publication(session, command.connector_id)
    if current is not None and current.published:
        return "already_published"
    if not uses_personal_oauth(definition):
        catalog = await find_catalog_record(session, TOOL_CATALOG_TABLE, command.connector_id)
        if catalog is None:
            raise DownstreamConnectorUnavailableError(command.connector_id)
        command.require_capabilities(ToolCatalogSnapshot.model_validate(catalog.snapshot))
    await _validate_published_namespace(session, frozenset({command.connector_id}))
    return 1 if current is None else current.revision + 1


async def _publish(
    session: DatabaseSession,
    command: PublishDownstreamConnectorAggregate,
    context: MutationContext,
) -> bool:
    revision = await _publication_revision(session, command, context.cipher)
    if revision == "already_published":
        return False
    context.fault("publication")
    await session.upsert(
        PUBLICATION_STATE_TABLE,
        UpsertCommand(
            key=PublicationStateKey(connector_id=command.connector_id),
            row=PublicationStateRecord(
                connector_id=command.connector_id,
                published=True,
                previously_published=True,
                revision=revision,
                updated_at=context.clock().isoformat(),
            ),
        ),
    )
    return True


async def _update_metadata(
    session: DatabaseSession,
    command: UpdateDownstreamConnectorMetadata,
    context: MutationContext,
) -> ConnectorDefinition:
    row = await session.find_one(
        CONNECTOR_DEFINITION_TABLE,
        Query(filter=Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, command.connector_id), projection=AllFields(), ordering=Unordered()),
    )
    if row is None:
        raise DownstreamConnectorNotFoundError(command.connector_id)
    definition = command.apply(CONNECTOR_DEFINITION_ADAPTER.validate_python(row.document))
    replacement = ReplaceDownstreamConnectorAggregate(
        expected_generation=await discovery_generation(session, command.connector_id),
        definition=definition,
        credential=KeepCredential(),
        catalog=KeepCatalog(),
        health=KeepHealth(),
        activation=PreserveActivation(),
        publication=PreservePublication(),
    )
    await _replace(session, replacement, context)
    return definition


async def delete_downstream_in_session(
    session: DatabaseSession,
    command: DeleteDownstreamConnectorAggregate,
    fault: DownstreamConnectorMutationFault,
) -> None:
    await remove_connector_target_exposures(session, command.connector_id)
    await delete_connector_invocation_policies(session, "downstream_mcp", command.connector_id)
    fault("activation")
    await session.delete(
        CAPABILITY_ACTIVATION_STATE_TABLE,
        DeleteQuery(AllOf((
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND, "downstream_mcp"),
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID, command.connector_id),
        ))),
    )
    for phase, table, field in (
        ("personal_tool_policy", PERSONAL_TOOL_POLICY_TABLE, PERSONAL_TOOL_POLICY_CONNECTOR_ID),
        ("personal_tool_catalogue", PERSONAL_TOOL_CATALOGUE_TABLE, PERSONAL_TOOL_CATALOGUE_CONNECTOR_ID),
        ("personal_tool_observations", PERSONAL_TOOL_OBSERVATION_TABLE, PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID),
        ("personal_refresh", PERSONAL_REFRESH_TABLE, PERSONAL_REFRESH_CONNECTOR_ID),
        ("personal_authorization_rejections", PERSONAL_AUTHORIZATION_REJECTION_TABLE, PERSONAL_AUTHORIZATION_REJECTION_CONNECTOR_ID),
        ("personal_discovery", PERSONAL_DISCOVERY_TABLE, PERSONAL_DISCOVERY_CONNECTOR_ID),
        ("personal_connections", PERSONAL_CONNECTION_TABLE, PERSONAL_CONNECTION_CONNECTOR_ID),
        ("personal_oauth_attempts", PERSONAL_OAUTH_ATTEMPT_TABLE, PERSONAL_OAUTH_ATTEMPT_CONNECTOR_ID),
        ("personal_oauth_configuration", PERSONAL_OAUTH_CONFIGURATION_TABLE, PERSONAL_OAUTH_CONFIGURATION_CONNECTOR_ID),
        ("personal_oauth_application", PERSONAL_OAUTH_APPLICATION_TABLE, PERSONAL_OAUTH_APPLICATION_CONNECTOR_ID),
        ("personal_oauth_setup", PERSONAL_OAUTH_SETUP_TABLE, PERSONAL_OAUTH_SETUP_CONNECTOR_ID),
        ("credential", CONNECTOR_CREDENTIAL_TABLE, CONNECTOR_CREDENTIAL_CONNECTOR_ID),
        ("catalog", TOOL_CATALOG_TABLE, TOOL_CATALOG_CONNECTOR_ID),
        ("health", CONNECTOR_HEALTH_TABLE, CONNECTOR_HEALTH_CONNECTOR_ID),
        ("definition", CONNECTOR_DEFINITION_TABLE, CONNECTOR_DEFINITION_CONNECTOR_ID),
        ("publication", PUBLICATION_STATE_TABLE, PUBLICATION_STATE_CONNECTOR_ID),
    ):
        fault(phase)
        await session.delete(table, DeleteQuery(Equals(field, command.connector_id)))
    await setup.close_deleted_setups_in_session(session, command.connector_id)
    await _record_change(session, command.connector_id, fault)


async def _admit_discovery(session: DatabaseSession, connector_id: str, cipher: TextCipher) -> DiscoveryAdmission:
    record = await session.find_one(
        CONNECTOR_DEFINITION_TABLE,
        Query(filter=Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, connector_id), projection=AllFields(), ordering=Unordered()),
    )
    if record is None:
        raise DiscoveryDefinitionMissingError(connector_id)
    definition = CONNECTOR_DEFINITION_ADAPTER.validate_python(record.document)
    credential = await find_credential_record(session, CONNECTOR_CREDENTIAL_TABLE, connector_id)
    if credential is None:
        if uses_personal_oauth(definition):
            raise PersonalDiscoveryUnavailableError(connector_id)
        raise DownstreamConnectorUnavailableError(connector_id)
    catalog = await find_catalog_record(session, TOOL_CATALOG_TABLE, connector_id)
    return DiscoveryAdmission(
        definition=definition,
        credential=CREDENTIAL_STATE_ADAPTER.validate_json(cipher.decrypt(credential.document)),
        catalog_revision=MissingCatalogRevision(state="missing") if catalog is None else PresentCatalogRevision(state="present", fingerprint=catalog_revision(ToolCatalogSnapshot.model_validate(catalog.snapshot))),
        aggregate_revision=await discovery_generation(session, connector_id),
    )


class DownstreamConnectorUnitOfWorkService:
    def __init__(
        self,
        database: Database,
        cipher: TextCipher,
        fault: DownstreamConnectorMutationFault,
        clock: Clock,
    ) -> None:
        self._database = database
        self._context = MutationContext(cipher=cipher, fault=fault, clock=clock)

    async def configuration_generation(self, connector_id: str) -> int:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await discovery_generation(session, connector_id)

    async def setup_generation(
        self, setup_id: UUID, definition: ConnectorDefinition, credential_replaced: bool, review_version: int,
    ) -> int:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await setup.require_update_in_session(
                session, setup_id, definition, credential_replaced, review_version, self._context.clock,
            )
            return await discovery_generation(session, definition.connector_id)

    async def admit_discovery(self, connector_id: str) -> DiscoveryAdmission:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await _admit_discovery(session, connector_id, self._context.cipher)

    async def create(self, command: CreateDownstreamConnectorAggregate) -> None:
        async def mutate(session: DatabaseSession) -> None:
            source = command.registration_source
            if isinstance(source, ReviewedRegistration) or (source != "standalone" and uses_personal_oauth(command.definition)):
                raise setup.DownstreamSetupConflict
            await _replace(session, command, self._context)
            if isinstance(source, UUID):
                await setup.register_setup_in_session(session, source, command.definition.connector_id, "shared")

        await self._run(mutate, command.definition.connector_id)

    async def create_personal_oauth(self, command: CreatePersonalOAuthConnectorAggregate) -> str:
        async def mutate(session: DatabaseSession) -> str:
            if not uses_personal_oauth(command.aggregate.definition):
                raise PersonalOAuthConfigurationUnavailable("Personal OAuth configuration unavailable")
            await _replace(session, command.aggregate, self._context)
            self._context.fault("personal_oauth_configuration")
            configuration = await install_personal_oauth_configuration(session, self._context.cipher, command.aggregate.definition.connector_id, command.configuration)
            self._context.fault("personal_oauth_configuration_saved")
            source = command.aggregate.registration_source
            if source != "standalone":
                setup_id, actor = (source.setup_id, source.actor) if isinstance(source, ReviewedRegistration) else (source, None)
                await setup.register_setup_in_session(
                    session, setup_id, configuration.connector_id, "personal",
                    actor=actor,
                    installation_id=configuration.installation_id,
                    saved_policy_revision=configuration.policy.revision,
                )
            return configuration.policy.revision

        return await self._run(mutate, command.aggregate.definition.connector_id)

    async def replace(self, command: ReplaceDownstreamConnectorAggregate) -> None:
        connector_id = command.definition.connector_id

        async def mutate(session: DatabaseSession) -> None:
            command.require_current(await discovery_generation(session, connector_id))
            await _replace(session, command, self._context)

        await self._run(mutate, connector_id)

    async def check_publication(self, command: PublishDownstreamConnectorAggregate) -> None:
        async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
            await _publication_revision(session, command, self._context.cipher)

    async def publish(self, command: PublishDownstreamConnectorAggregate) -> bool:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            changed = await _publish(session, command, self._context)
            if changed:
                await append_event_in_session(session, connector_publication_changed_event(command.connector_id, "published"))
            return changed

    async def update_metadata(self, command: UpdateDownstreamConnectorMetadata) -> ConnectorDefinition:
        return await self._run(
            lambda session: _update_metadata(session, command, self._context), command.connector_id
        )

    async def invalidate(self, command: InvalidateDownstreamConnectorAggregate) -> None:
        async def mutate(session: DatabaseSession) -> None:
            self._context.fault("catalog")
            await _delete_catalog(session, command.connector_id)
            await _write_health(session, command.health, self._context.fault)
            # Authorization invalidation suspends exposure, not saved tool choices.
            await _unpublish(
                session, command.connector_id, self._context.fault, self._context.clock
            )

        await self._run(mutate, command.connector_id)

    async def apply_discovery(self, command: ApplyDiscoveredCatalog) -> None:
        async def mutate(session: DatabaseSession) -> None:
            try:
                current = await _admit_discovery(session, command.connector_id, self._context.cipher)
            except DownstreamConnectorUnavailableError as error:
                raise ObsoleteDownstreamCatalogError(command.connector_id) from error
            if current != command.admission:
                raise ObsoleteDownstreamCatalogError(command.connector_id)
            self._context.fault("catalog")
            if isinstance(command.catalog, DeleteCatalog):
                await _delete_catalog(session, command.connector_id)
            elif isinstance(command.catalog, ToolCatalogSnapshot):
                await replace_catalog(
                    session,
                    TOOL_CATALOG_TABLE,
                    ReplaceToolCatalog(snapshot=command.catalog),
                )
            await _validate_published_namespace(session, frozenset())
            await _write_health(session, command.health, self._context.fault)
            if command.preserve_activation:
                await command.require_retained_activation(SessionActivationReader(session, CAPABILITY_ACTIVATION_STATE_TABLE))
                return
            for kind, names in command.activation_keys():
                await _reconcile_activation(session, command.connector_id, names, self._context.fault, kind)

        await self._run(mutate, command.connector_id)

    async def _run[Result](self, mutation: Callable[[DatabaseSession], Awaitable[Result]], connector_id: str) -> Result:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            result = await mutation(session)
            await _record_change(session, connector_id, self._context.fault)
            return result


async def _record_change(session: DatabaseSession, connector_id: str, fault: DownstreamConnectorMutationFault) -> None:
    await advance_discovery_generation(session, connector_id)
    fault("event")
    await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", connector_id))


def utc_clock() -> datetime:
    return datetime.now(UTC)
