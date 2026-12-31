from collections.abc import Sequence

from umbod.core.connectors.downstream_mcp.stores.personal.oauth.application_schema import PERSONAL_OAUTH_APPLICATION_TABLE

from umbod.core.connectors.downstream_mcp.stores.personal.oauth.setup_schema import PERSONAL_OAUTH_SETUP_TABLE

from umbod.core.connectors.downstream_mcp.stores.personal.connections.discovery_schema import PERSONAL_DISCOVERY_TABLE

from umbod.core.connectors.downstream_mcp.stores.discovery_generation import DISCOVERY_GENERATION_TABLE

from umbod.core.connectors.downstream_mcp.stores.personal.oauth.refresh_schema import PERSONAL_REFRESH_TABLE

from umbod.core.connectors.downstream_mcp.stores.personal.connections.authorization_health_schema import PERSONAL_AUTHORIZATION_REJECTION_TABLE

from umbod.core.connectors.downstream_mcp.stores.personal.tools.schema import PERSONAL_TOOL_POLICY_TABLE, PERSONAL_TOOL_OBSERVATION_TABLE, PERSONAL_TOOL_CATALOGUE_TABLE

from umbod.core.connectors.downstream_mcp.stores.personal.oauth.configuration_schema import PERSONAL_OAUTH_CONFIGURATION_TABLE

from umbod.core.connectors.downstream_mcp.stores.personal.oauth.schema import PERSONAL_OAUTH_ATTEMPT_TABLE

from umbod.proxies import PydanticModel
from umbod.core.administrator.action_reviews.schema import ACTION_REVIEWS
from umbod.core.agent_behaviour.schema import AGENT_BEHAVIOUR_TABLES
from umbod.core.agent_tokens.schema import AGENT_CREDENTIAL_TABLES
from umbod.core.activation.stores.schema import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.capabilities.descriptions.stores.schema import (
    CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
)
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.invocation import APPROVAL_NONCE_TABLE
from umbod.core.invocation import CONNECTOR_INVOCATION_POLICY_TABLE
from umbod.core.connectors.downstream_mcp.stores.schema import (
    PERSONAL_CONNECTION_TABLE,
    CONNECTOR_CREDENTIAL_TABLE,
    CONNECTOR_DEFINITION_TABLE,
    CONNECTOR_HEALTH_TABLE,
    TOOL_CATALOG_TABLE,
)
from umbod.core.connectors.sdk.drafts.schema import SDK_CONNECTOR_DRAFT_TABLES
from umbod.core.connectors.sdk.installed.schema import FENCE, INSTALLATIONS
from umbod.core.connectors.sdk.managed.schema import SDK_MANAGED_CONNECTOR_TABLES
from umbod.core.connectors.downstream_setup_schema import SETUPS as DOWNSTREAM_MCP_SETUPS
from umbod.core.connectors.sdk.setup.schema import SETUPS as SDK_HTTP_SETUPS
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE,
    CAPABILITY_REVISION_TABLE,
    CONNECTOR_PERMISSION_TABLE,
)
from umbod.core.group_grants.schema import GRANT_TABLE as EXPLICIT_GRANT_TABLE
from umbod.core.groups.stores.schema import GROUP_INSTANCE_RESERVATION_TABLE, GROUP_TABLE
from umbod.core.identity_directory.schema import DIRECTORY_TABLES
from umbod.core.personal_access_tokens.install_claim_schema import INSTALL_CLAIM_TABLES
from umbod.core.personal_access_tokens.schema import PERSONAL_ACCESS_TOKEN_TABLES
from umbod.core.system_settings.provider_group_mappings.schema import (
    PROVIDER_GROUP_MAPPINGS_TABLE,
)
from umbod.core.skills.github_app_schema import GITHUB_APP_CONNECTION_TABLE
from umbod.core.skills.schema import SKILL_SOURCE_TABLE
from umbod.core.skills.setup_schema import SKILL_SOURCE_SETUP_TABLE
from umbod.core.skills.snapshot_schema import (
    PENDING_SKILL_SNAPSHOT_TABLE,
    PUBLISHED_SKILL_SNAPSHOT_TABLE,
)
from umbod.core.system_settings.schema import SYSTEM_SETTINGS_TABLE
from umbod.core.usage.schema import USAGE_TABLES
from .group_reconciliation import reconcile_group_catalogue
from .migrations.skill_grants import RETIRED_GRANT_TABLES
from umbod.core.filesystem.stores.schema import BOUNDARY_TABLE, NODE_TABLE, OWNER_TABLE, GRANT_TABLE
from umbod.core.filesystem.stores.uploads import UPLOAD_TABLE
from umbod.core.filesystem.stores.homes import HOME_TABLE
from umbod.core.filesystem.stores.namespaces import NAMESPACE_TABLE, adopt_existing_homes
from umbod.core.persistence.data_migrations import DATA_MIGRATIONS_TABLE
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.persistence import Database, Table
from umbod.core.messaging import CHECKPOINT_TABLE, EVENT_TABLE
from umbod.core.messaging.stores.routed_schema import ROUTED_EVENT_TABLES
from umbod.core.messaging.stores.subscription_grants import SUBSCRIPTION_GRANT_TABLE
from umbod.infrastructure.key_value.webhook_records import WEBHOOK_TABLE

APPLICATION_PERSISTENCE_TABLES: Sequence[Table[PydanticModel, PydanticModel]] = (
    NODE_TABLE,
    OWNER_TABLE,
    GRANT_TABLE,
    UPLOAD_TABLE,
    HOME_TABLE,
    NAMESPACE_TABLE,
    PUBLICATION_STATE_TABLE,
    CAPABILITY_ACTIVATION_STATE_TABLE,
    CONNECTOR_INVOCATION_POLICY_TABLE,
    APPROVAL_NONCE_TABLE,
    GROUP_TABLE,
    GROUP_INSTANCE_RESERVATION_TABLE,
    EXPLICIT_GRANT_TABLE,
    *DIRECTORY_TABLES,
    *PERSONAL_ACCESS_TOKEN_TABLES,
    *INSTALL_CLAIM_TABLES,
    *USAGE_TABLES,
    *AGENT_BEHAVIOUR_TABLES,
    *AGENT_CREDENTIAL_TABLES,
    *SDK_CONNECTOR_DRAFT_TABLES,
    *SDK_MANAGED_CONNECTOR_TABLES,
    SDK_HTTP_SETUPS,
    DOWNSTREAM_MCP_SETUPS,
    SYSTEM_SETTINGS_TABLE,
    SKILL_SOURCE_TABLE,
    GITHUB_APP_CONNECTION_TABLE,
    PENDING_SKILL_SNAPSHOT_TABLE,
    PUBLISHED_SKILL_SNAPSHOT_TABLE,
    PROVIDER_GROUP_MAPPINGS_TABLE,
    CONNECTOR_PERMISSION_TABLE,
    CAPABILITY_PERMISSION_TABLE,
    CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
    CONNECTOR_DEFINITION_TABLE,
    CONNECTOR_CREDENTIAL_TABLE,
    PERSONAL_CONNECTION_TABLE,
    PERSONAL_DISCOVERY_TABLE,
    PERSONAL_AUTHORIZATION_REJECTION_TABLE,
    PERSONAL_REFRESH_TABLE,
    PERSONAL_OAUTH_ATTEMPT_TABLE,
    PERSONAL_OAUTH_CONFIGURATION_TABLE,
    PERSONAL_OAUTH_APPLICATION_TABLE,
    PERSONAL_OAUTH_SETUP_TABLE,
    PERSONAL_TOOL_POLICY_TABLE,
    PERSONAL_TOOL_OBSERVATION_TABLE,
    TOOL_CATALOG_TABLE,
    CONNECTOR_HEALTH_TABLE,
    DISCOVERY_GENERATION_TABLE,
    EVENT_TABLE,
    CHECKPOINT_TABLE,
    *ROUTED_EVENT_TABLES,
    SUBSCRIPTION_GRANT_TABLE,
    SKILL_SOURCE_SETUP_TABLE,
    PERSONAL_TOOL_CATALOGUE_TABLE,
    DATA_MIGRATIONS_TABLE,
    ACTION_REVIEWS,
    FENCE,
    INSTALLATIONS,
    WEBHOOK_TABLE,
    BOUNDARY_TABLE,
    CAPABILITY_REVISION_TABLE,
)

def validate_application_columns(columns: set[tuple[str, str]]) -> None:
    if any(table in RETIRED_GRANT_TABLES for table, _ in columns):
        raise PersistenceStartupError("Unexpected legacy grant table in current schema")
    for table in APPLICATION_PERSISTENCE_TABLES:
        if any((table.name, field.name) not in columns for field in table.row_codec.fields):
            raise PersistenceStartupError(f"Application schema is missing required columns for {table.name}")


async def prepare_application_schema(database: Database) -> None:
    await database.ensure_schema(APPLICATION_PERSISTENCE_TABLES)
    await reconcile_group_catalogue(database)
    await adopt_existing_homes(database)
