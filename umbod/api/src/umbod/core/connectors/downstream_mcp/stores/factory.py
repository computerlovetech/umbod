from dataclasses import dataclass

from ..personal.oauth.applications import PersonalOAuthApplicationStore
from .personal.oauth.applications import EncryptedPersonalOAuthApplicationStore, UnavailablePersonalOAuthApplicationStore

from ..personal.oauth.setup import PersonalOAuthSetupStore
from .personal.oauth.setup import PersonalOAuthSetupStoreService

from ..personal.tools import (
    PersonalRuntimeCredentialSource,
    PersonalToolAccessStore,
    PersonalToolDiscoveryReader,
    PersonalToolPolicyStore,
)
from ..personal.tools.ports import PersonalToolAdministration
from .personal.tools.administration import PersonalToolAdministrationStore
from .personal.tools.discovery import PersonalToolDiscoveryStore

from ..personal.oauth.refresh import PersonalRefreshStore
from .personal.oauth.refresh import EncryptedPersonalRefreshStore

from ..personal.connections import PersonalAuthorizationHealthStore, PersonalConnectionStore
from .personal.connections.authorization_health import EncryptedPersonalAuthorizationHealthStore

from .personal.runtime.authorizations import SavedOAuthPersonalBindingPolicy, SavedOAuthPersonalCredentialStrategy
from .personal.runtime.credentials import RevalidatedPersonalCredentialSource
from .personal.tools.access import EncryptedPersonalToolAccessStore
from .personal.tools.policies import PersonalToolPolicyStoreService

from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationStore
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.configurations import EncryptedPersonalOAuthConfigurationStore

from umbod.core.connectors.downstream_mcp.personal.oauth.authorization import PersonalOAuthAttemptStore
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.attempts import EncryptedPersonalOAuthAttemptStore

from umbod.core.connectors.downstream_mcp.stores.personal.connections.store import DefinitionBoundPersonalConnectionStore

from umbod.core.activation import ActivationStore, CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.activation.stores.service import CapabilityActivationStoreService
from umbod.core.configuration.persistence import TextCipher
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    DownstreamConnectorUnitOfWork,
    no_downstream_connector_mutation_fault,
)
from umbod.core.connectors.downstream_mcp.stores.catalogs import ToolCatalogStoreService
from umbod.core.connectors.downstream_mcp.stores.credentials import (
    EncryptedCredentialStoreService,
)
from umbod.core.connectors.downstream_mcp.stores.definitions import (
    ConnectorDefinitionStoreService,
)
from umbod.core.connectors.downstream_mcp.stores.health import ConnectorHealthStoreService
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorDefinitionStore,
    ConnectorHealthStore,
    EncryptedCredentialStore,
    ToolCatalogStore,
)
from umbod.core.connectors.downstream_mcp.stores.schema import (
    CONNECTOR_CREDENTIAL_TABLE,
    CONNECTOR_DEFINITION_TABLE,
    CONNECTOR_HEALTH_TABLE,
    TOOL_CATALOG_TABLE,
)
from umbod.core.persistence import Database


@dataclass(frozen=True)
class DownstreamMcpStores:
    definitions: ConnectorDefinitionStore
    credentials: EncryptedCredentialStore
    catalogs: ToolCatalogStore
    health: ConnectorHealthStore
    publishing: ConnectorPublishingStore
    activations: ActivationStore
    unit_of_work: DownstreamConnectorUnitOfWork
    personal_tool_policies: PersonalToolPolicyStore
    personal_tool_administration: PersonalToolAdministration
    personal_tool_access: PersonalToolAccessStore
    personal_tool_discovery: PersonalToolDiscoveryReader
    personal_runtime_credentials: PersonalRuntimeCredentialSource
    personal_authorization_health: PersonalAuthorizationHealthStore
    personal_refresh: PersonalRefreshStore
    personal_connections: PersonalConnectionStore
    personal_oauth_attempts: PersonalOAuthAttemptStore
    personal_oauth_configurations: PersonalOAuthConfigurationStore
    personal_oauth_setup: PersonalOAuthSetupStore
    personal_oauth_applications: PersonalOAuthApplicationStore


async def create_downstream_mcp_stores(
    cipher: TextCipher,
    database: Database,
    *,
    oauth_application_encryption_available: bool,
) -> DownstreamMcpStores:
    from ..management.aggregate_unit_of_work import DownstreamConnectorUnitOfWorkService, utc_clock

    personal_binding_policy = SavedOAuthPersonalBindingPolicy(cipher)
    personal_tool_access = EncryptedPersonalToolAccessStore(database, cipher, personal_binding_policy)
    policies = PersonalToolPolicyStoreService(database, utc_clock, no_downstream_connector_mutation_fault)
    return DownstreamMcpStores(
        personal_oauth_applications=(
            EncryptedPersonalOAuthApplicationStore(database, cipher, utc_clock)
            if oauth_application_encryption_available
            else UnavailablePersonalOAuthApplicationStore()
        ),
        personal_oauth_setup=PersonalOAuthSetupStoreService(database, cipher, utc_clock),
        personal_refresh=EncryptedPersonalRefreshStore(database, cipher, utc_clock),
        personal_authorization_health=EncryptedPersonalAuthorizationHealthStore(database, cipher),
        personal_tool_policies=policies,
        personal_tool_administration=PersonalToolAdministrationStore(database, cipher, personal_binding_policy, policies),
        personal_tool_access=personal_tool_access,
        personal_tool_discovery=PersonalToolDiscoveryStore(database, cipher, personal_binding_policy),
        personal_runtime_credentials=RevalidatedPersonalCredentialSource(
            database, personal_tool_access, SavedOAuthPersonalCredentialStrategy(database, cipher),
        ),
        personal_oauth_configurations=EncryptedPersonalOAuthConfigurationStore(database, cipher),
        personal_oauth_attempts=EncryptedPersonalOAuthAttemptStore(database, cipher, utc_clock),
        personal_connections=DefinitionBoundPersonalConnectionStore(database, cipher),
        definitions=ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE),
        credentials=EncryptedCredentialStoreService(
            database,
            CONNECTOR_CREDENTIAL_TABLE,
            cipher,
        ),
        catalogs=ToolCatalogStoreService(database, TOOL_CATALOG_TABLE),
        health=ConnectorHealthStoreService(database, CONNECTOR_HEALTH_TABLE),
        publishing=ConnectorPublishingStoreService(database, PUBLICATION_STATE_TABLE),
        activations=CapabilityActivationStoreService(database, CAPABILITY_ACTIVATION_STATE_TABLE),
        unit_of_work=DownstreamConnectorUnitOfWorkService(
            database,
            cipher,
            no_downstream_connector_mutation_fault,
            utc_clock,
        ),
    )
