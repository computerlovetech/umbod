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
from umbod.core.persistence import Database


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
