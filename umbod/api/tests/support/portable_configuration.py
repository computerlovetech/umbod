from collections.abc import Mapping
from uuid import UUID

from umbod_sdk.connectors.api.targets import TargetRef
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.portable.managed.binding_deletion import (
    PreparedBindingDeletion, delete_binding_in_session, prepare_binding_in_session,
)
from umbod.core.connectors.portable.managed.binding_management import BindingSelection
from umbod.core.connectors.portable.managed.http_authentication import PortableHttpAuthenticationKey
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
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
from umbod.core.persistence import AllFields, Database, Equals, Query, TransactionMode, Unordered


def binding_selection(key: PortableHttpAuthenticationKey, version: UUID) -> BindingSelection:
    return BindingSelection(key.connector_id, key.expected_active_revision_id, TargetRef(HTTP_INVENTORY.kind, key.target_id), version)


async def remove_saved_binding(database: Database, key: PortableHttpAuthenticationKey, version: UUID) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        target = await prepare_binding_in_session(session, binding_selection(key, version))
        assert isinstance(target, PreparedBindingDeletion)
        assert await delete_binding_in_session(session, target) is True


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
