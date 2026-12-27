from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from messaging.ports import EventStream
from tests.persistence_runtime import create_inmemory_runtime, prepared_inmemory_runtime
from umbod.core.activation import (
    CAPABILITY_ACTIVATION_STATE_TABLE,
    ActivationStore,
    create_capability_activation_store,
)
from umbod.core.activation.stores.service import CapabilityActivationStoreService
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.management import (
    CreateDownstreamConnectorAggregate,
    DeleteDownstreamConnectorAggregate,
    DownstreamConnectorUnitOfWork,
    no_downstream_connector_mutation_fault,
    DownstreamConnectorUnitOfWorkService,
    InMemoryDownstreamConnectorUnitOfWork,
    PreservePublication,
    ReconcileActivation,
    ReplaceCatalog,
    ReplaceCredential,
    ReplaceHealth,
    utc_clock,
)
from umbod.core.connectors.downstream_mcp.management.aggregate_unit_of_work import delete_downstream_in_session
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorHealthy,
    DiscoveredToolWithoutOutputSchema,
    ToolIdentity,
    StaticBearerConnectorDefinition,
    StaticBearerCredentialState,
    ToolCatalogSnapshot,
)
from umbod.core.connectors.downstream_mcp.personal.connections import (
    InMemoryPersonalConnectionStore,
    PersonalConnectionStore,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.ports import (
    PersonalOAuthSetupStore,
)
from umbod.core.connectors.downstream_mcp.stores import (
    CONNECTOR_CREDENTIAL_TABLE,
    CONNECTOR_DEFINITION_TABLE,
    CONNECTOR_HEALTH_TABLE,
    TOOL_CATALOG_TABLE,
    ConnectorDefinitionStore,
    ConnectorDefinitionStoreService,
    ConnectorHealthStore,
    ConnectorHealthStoreService,
    EncryptedCredentialStore,
    EncryptedCredentialStoreService,
    ToolCatalogStore,
    ToolCatalogStoreService,
)
from umbod.core.connectors.downstream_mcp.stores.personal.connections.store import (
    EncryptedPersonalConnectionStore,
)
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.setup import (
    PersonalOAuthSetupStoreService,
)
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.persistence import Database, TransactionMode
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService


async def delete_aggregate(
    database: Database, connector_id: str,
    fault: Callable[[str], None] = no_downstream_connector_mutation_fault,
) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await delete_downstream_in_session(session, DeleteDownstreamConnectorAggregate(connector_id=connector_id), fault)


class AggregateHarness(Protocol):
    personal_oauth_setup: PersonalOAuthSetupStore
    unit_of_work: DownstreamConnectorUnitOfWork
    events: EventStream
    personal_connections: PersonalConnectionStore
    definitions: ConnectorDefinitionStore
    credentials: EncryptedCredentialStore
    catalogs: ToolCatalogStore
    health: ConnectorHealthStore
    publishing: ConnectorPublishingStore
    activations: ActivationStore


class Harness:
    def __init__(
        self,
        unit_of_work: DownstreamConnectorUnitOfWork,
        definitions: ConnectorDefinitionStore,
        credentials: EncryptedCredentialStore,
        catalogs: ToolCatalogStore,
        health: ConnectorHealthStore,
        publishing: ConnectorPublishingStore,
        activations: ActivationStore,
        personal_connections: PersonalConnectionStore,
        events: EventStream,
        personal_oauth_setup: PersonalOAuthSetupStore,
    ) -> None:
        self.personal_oauth_setup = personal_oauth_setup
        self.events = events
        self.unit_of_work = unit_of_work
        self.personal_connections = personal_connections
        self.definitions = definitions
        self.credentials = credentials
        self.catalogs = catalogs
        self.health = health
        self.publishing = publishing
        self.activations = activations


def command() -> CreateDownstreamConnectorAggregate:
    checked_at = datetime(2026, 1, 2, tzinfo=UTC)
    return CreateDownstreamConnectorAggregate(
        definition=StaticBearerConnectorDefinition(
            connector_id="alpha",
            display_name="Alpha",
            capability_description="Manage downstream tools",
            endpoint_url="https://example.test/mcp",
        ),
        credential=ReplaceCredential(
            credential=StaticBearerCredentialState(
                connector_id="alpha", bearer_token="secret-token"
            )
        ),
        catalog=ReplaceCatalog(
            snapshot=ToolCatalogSnapshot(
                connector_id="alpha", discovered_at=checked_at, tools=()
            )
        ),
        health=ReplaceHealth(
            health=ConnectorHealthy(connector_id="alpha", checked_at=checked_at)
        ),
        activation=ReconcileActivation(operation_names=()),
        publication=PreservePublication(),
    )


async def database_harness(
    database: Database, fault: Callable[[str], None]
) -> AggregateHarness:
    definitions = ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE)
    credentials = EncryptedCredentialStoreService(
        database,
        CONNECTOR_CREDENTIAL_TABLE,
        AuthenticatedTextCipher("unit-of-work-secret"),
    )
    catalogs = ToolCatalogStoreService(database, TOOL_CATALOG_TABLE)
    health = ConnectorHealthStoreService(database, CONNECTOR_HEALTH_TABLE)
    activations = await create_capability_activation_store(database)
    publishing = await create_connector_publishing_store(database)
    return Harness(
        DownstreamConnectorUnitOfWorkService(
            database, AuthenticatedTextCipher("unit-of-work-secret"), fault, utc_clock
        ),
        definitions,
        credentials,
        catalogs,
        health,
        publishing,
        activations,
        EncryptedPersonalConnectionStore(
            database, AuthenticatedTextCipher("unit-of-work-secret")
        ),
        DatabaseEventStream(database),
        PersonalOAuthSetupStoreService(
            database, AuthenticatedTextCipher("unit-of-work-secret"), utc_clock
        ),
    )


async def detached_inmemory_harness(fault: Callable[[str], None]) -> AggregateHarness:
    from umbod.core.connectors.downstream_mcp.stores.personal.oauth.configurations import (
        EncryptedPersonalOAuthConfigurationStore,
    )

    definition_database = create_inmemory_runtime().database
    definitions = ConnectorDefinitionStoreService(
        definition_database, CONNECTOR_DEFINITION_TABLE
    )
    configurations = EncryptedPersonalOAuthConfigurationStore(
        definition_database, AuthenticatedTextCipher("unit-of-work-secret")
    )
    credentials = EncryptedCredentialStoreService(
        create_inmemory_runtime().database,
        CONNECTOR_CREDENTIAL_TABLE,
        AuthenticatedTextCipher("unit-of-work-secret"),
    )
    catalogs = ToolCatalogStoreService(
        create_inmemory_runtime().database, TOOL_CATALOG_TABLE
    )
    health = ConnectorHealthStoreService(
        create_inmemory_runtime().database, CONNECTOR_HEALTH_TABLE
    )
    database = create_inmemory_runtime().database
    activations = CapabilityActivationStoreService(
        database, CAPABILITY_ACTIVATION_STATE_TABLE
    )
    publishing = ConnectorPublishingStoreService(database, PUBLICATION_STATE_TABLE)
    personal = InMemoryPersonalConnectionStore()
    events = DatabaseEventStream(create_inmemory_runtime().database)
    setup = PersonalOAuthSetupStoreService(
        definition_database, AuthenticatedTextCipher("unit-of-work-secret"), utc_clock
    )
    return Harness(
        InMemoryDownstreamConnectorUnitOfWork(
            definitions,
            credentials,
            catalogs,
            health,
            activations,
            publishing,
            fault,
            configurations,
            events,
            setup,
        ),
        definitions,
        credentials,
        catalogs,
        health,
        publishing,
        activations,
        personal,
        events,
        setup,
    )


async def database_inmemory_harness(fault: Callable[[str], None]) -> AggregateHarness:
    return await database_harness((await prepared_inmemory_runtime()).database, fault)


def published_prefix_command(
    connector_id: str, tool_name_prefix: str
) -> CreateDownstreamConnectorAggregate:
    checked_at = datetime(2026, 1, 2, tzinfo=UTC)
    return CreateDownstreamConnectorAggregate(
        definition=StaticBearerConnectorDefinition(
            connector_id=connector_id,
            display_name=connector_id.title(),
            tool_name_prefix=tool_name_prefix,
            capability_description=f"Manage {connector_id} tools",
            endpoint_url=f"https://{connector_id}.test/mcp",
        ),
        credential=ReplaceCredential(
            credential=StaticBearerCredentialState(
                connector_id=connector_id, bearer_token="secret-token"
            )
        ),
        catalog=ReplaceCatalog(
            snapshot=ToolCatalogSnapshot(
                connector_id=connector_id,
                discovered_at=checked_at,
                tools=(
                    DiscoveredToolWithoutOutputSchema(
                        identity=ToolIdentity(
                            connector_id=connector_id, downstream_name="search"
                        ),
                        title="Search",
                        description="Search",
                        input_schema={"type": "object"},
                    ),
                ),
            )
        ),
        health=ReplaceHealth(
            health=ConnectorHealthy(connector_id=connector_id, checked_at=checked_at)
        ),
        activation=ReconcileActivation(operation_names=("search",)),
        publication=PreservePublication(),
    )
