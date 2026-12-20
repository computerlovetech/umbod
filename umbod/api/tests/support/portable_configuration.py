from collections.abc import Mapping
from uuid import UUID

from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.portable.managed.catalog_models import ConfigurationReplacementResult, SavedConfiguration
from umbod.core.connectors.portable.managed.configuration import save_configuration
from umbod.core.connectors.portable.managed.catalog_store import ConfigurationSnapshot, DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.factory import create_target_readiness
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.target_readiness import TargetReadiness
from umbod.core.connectors.portable.managed.readiness_ports import SavedConfigurationGeneration
from umbod.core.connectors.portable.managed.schema import (
    CONFIGURATION_CONNECTOR_ID,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_READINESS_TABLE,
    READINESS_CONNECTOR_ID,
)
from umbod.core.persistence import AllFields, Database, Equals, Query, Unordered


async def ready_snapshot(database: Database, connector_id: UUID) -> SavedConfigurationGeneration:
    async with database.read_session() as session:
        state = await session.find_one(
            MANAGED_READINESS_TABLE, Query(Equals(READINESS_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
        )
        assert state is not None and state.ready
        configuration = await session.find_one(
            MANAGED_CONFIGURATION_TABLE, Query(Equals(CONFIGURATION_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
        )
        assert configuration is not None
        return SavedConfigurationGeneration(UUID(state.generation), dict(configuration.configuration.root))


def configuration_targets(database: Database) -> TargetReadiness:
    http = DatabasePortableHttpAuthenticationStore(
        database, AuthenticatedTextCipher("portable-configuration-tests"), bearer_encryption_available=True,
    )
    return create_target_readiness(database, http)


async def valid_settings(_connector_id: UUID, _revision_id: UUID, _configuration: SavedConfiguration) -> ConnectorConfigurationCheckResult:
    return ConnectorConfigurationCheckResult(valid=True)


async def save_settings(database: Database, connector_id: UUID, values: Mapping[str, object]) -> ConfigurationReplacementResult:
    catalog = DatabaseManagedConnectorCatalogStore(database)
    current = await catalog.read_configuration(connector_id)
    result = await save_configuration(
        catalog, connector_id, values, expected_revision=current.revision, expected_active_revision_id=UUID(current.active_revision_id),
        changes=(), targets=configuration_targets(database), check=valid_settings,
    )
    return result.settings if isinstance(result, ConfigurationSnapshot) else result
