from collections.abc import Mapping
from uuid import UUID

from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.portable.managed.catalog_models import ConfigurationReplacementResult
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


async def save_settings(database: Database, connector_id: UUID, values: Mapping[str, object]) -> ConfigurationReplacementResult:
    catalog = DatabaseManagedConnectorCatalogStore(database)
    current = await catalog.read_configuration(connector_id)
    result = await catalog.replace_with_targets(
        connector_id, values, expected_revision=current.revision, expected_active_revision_id=UUID(current.active_revision_id),
        changes=(), targets=configuration_targets(database),
    )
    return result.settings if isinstance(result, ConfigurationSnapshot) else result
