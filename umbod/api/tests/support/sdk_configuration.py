from collections.abc import Mapping
from uuid import UUID

from umbod_sdk.connectors.api.targets import TargetRef
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.managed.binding_deletion import (
    PreparedBindingDeletion, delete_binding_in_session, prepare_binding_in_session,
)
from umbod.core.connectors.sdk.managed.binding_management import BindingSelection
from umbod.core.connectors.sdk.managed.http_authentication import SdkHttpAuthentication, SdkHttpAuthenticationKey
from umbod.core.connectors.sdk.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.sdk.managed.catalog_models import ConfigurationRejection, ManagedConnectorConfiguration, SavedConfiguration
from umbod.core.connectors.sdk.managed.configuration import (
    PreparedConfiguration, RejectedSettings, apply_reviewed_configuration_in_session, prepare_configuration_in_session, validate_candidate,
)
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore, KeepSettings
from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.target_readiness import TargetReadiness
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.managed.readiness_ports import SavedConfigurationGeneration
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.schema import (
    CONFIGURATION_CONNECTOR_ID,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_READINESS_TABLE,
    READINESS_CONNECTOR_ID,
    ManagedTargetKey,
)
from umbod.core.persistence import AllFields, Database, Equals, Query, ReadSession, TransactionMode, Unordered


def binding_selection(key: SdkHttpAuthenticationKey, version: UUID) -> BindingSelection:
    return BindingSelection(key.connector_id, key.expected_active_revision_id, TargetRef(HTTP_INVENTORY.kind, key.target_id), version)


async def remove_saved_binding(database: Database, key: SdkHttpAuthenticationKey, version: UUID) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        target = await prepare_binding_in_session(session, binding_selection(key, version))
        assert isinstance(target, PreparedBindingDeletion)
        assert await delete_binding_in_session(session, target) is True


async def begin_saved_check(database: Database, connector_id: UUID) -> SavedConfigurationGeneration:
    targets = await DatabasePinnedSdkSourceReader(database).read_pinned_targets(connector_id)
    saved = await DatabaseManagedSdkReadinessStore(database).begin_configuration_check(connector_id, targets.pin)
    assert isinstance(saved, SavedConfigurationGeneration)
    return saved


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
    http = DatabaseSdkHttpAuthenticationStore(
        database, AuthenticatedTextCipher("sdk-configuration-tests"), bearer_encryption_available=True,
    )
    return create_target_readiness(database, http)


async def valid_settings(_connector_id: UUID, _revision_id: UUID, _configuration: SavedConfiguration) -> ConnectorConfigurationCheckResult:
    return ConnectorConfigurationCheckResult(valid=True)


async def allow_commit(session: ReadSession) -> bool:
    return True


async def put_binding(
    database: Database, store: DatabaseSdkHttpAuthenticationStore,
    key: SdkHttpAuthenticationKey, authentication: SdkHttpAuthentication,
) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        snapshot = await store.read_in_session(session, key.connector_id)
        assert snapshot.pin.revision.revision_id == key.expected_active_revision_id
        declaration = next(item for item in snapshot.targets if item.target_id == key.target_id)
        target = ManagedTargetKey.for_revision(key.connector_id, key.expected_active_revision_id, key.target_id)
        await store.save_in_session(session, target, authentication, declaration)


async def _commit_candidate(database: Database, prepared: PreparedConfiguration) -> None:
    checked = await validate_candidate(prepared, valid_settings)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)


async def rotate_binding(
    database: Database, store: DatabaseSdkHttpAuthenticationStore,
    key: SdkHttpAuthenticationKey, authentication: SdkHttpAuthentication,
) -> None:
    current = await DatabaseManagedConnectorCatalogStore(database).read_configuration(key.connector_id)
    async with database.read_session() as session:
        snapshot = await store.read_in_session(session, key.connector_id)
        version = snapshot.configured[key.target_id].version
        change = store.reviewed_changes({key.target_id: authentication}, {key.target_id: version})
        prepared = await prepare_configuration_in_session(
            session, key.connector_id, KeepSettings.UNCHANGED, expected_revision=current.revision,
            expected_active_revision_id=key.expected_active_revision_id, changes=(change,), targets=create_target_readiness(database, store),
        )
    await _commit_candidate(database, prepared)


async def save_settings(
    database: Database, connector_id: UUID, values: Mapping[str, object],
) -> ManagedConnectorConfiguration | ConfigurationRejection:
    catalog = DatabaseManagedConnectorCatalogStore(database)
    current = await catalog.read_configuration(connector_id)
    try:
        async with database.read_session() as session:
            prepared = await prepare_configuration_in_session(
                session, connector_id, values, expected_revision=current.revision,
                expected_active_revision_id=UUID(current.active_revision_id), changes=(), targets=configuration_targets(database),
            )
        await _commit_candidate(database, prepared)
    except RejectedSettings as error:
        return error.rejection
    return await catalog.read_configuration(connector_id)
