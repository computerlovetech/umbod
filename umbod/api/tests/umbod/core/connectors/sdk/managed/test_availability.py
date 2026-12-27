from uuid import UUID

import pytest
import pytest_asyncio

from tests.support.sdk_configuration import allow_commit, configuration_targets, save_settings, valid_settings
from tests.support.sdk_revision_application import BASELINE_SOURCE, SAVED_VALUES, RevisionTestRuntime
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.administrator.connectors.deletion import ConnectorDeletion, DeletionRejected
from umbod.core.connectors.sdk.installed.models import InstalledOrigin, InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed.administrative_inventory import ManagedAdministrativeInventory
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.catalog_models import StaleConfiguration
from umbod.core.connectors.sdk.managed.configuration import (
    apply_reviewed_configuration_in_session, prepare_configuration_in_session, validate_candidate,
)
from umbod.core.connectors.sdk.managed.pinned_source import (
    DatabasePinnedSdkSourceReader, PinnedSdkSourceUnavailable, require_managed_permission_target,
)
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.runtime_projection import (
    DatabaseSdkProjection, SdkAdmission, SdkIneligible, read_sdk_admission,
)
from umbod.core.connectors.sdk.managed.schema import ACTIVE_REVISION_CONNECTOR_ID, MANAGED_ACTIVE_REVISION_TABLE
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.persistence import Database, DeleteQuery, Equals, TransactionMode
from umbod.core.publishing.factories import create_connector_publishing_store

pytestmark = pytest.mark.asyncio

_PACKAGE = InstalledPackage("example-tools", "/data/example_tools-1.dist-info", ("greeter",))


class _GreeterReader:
    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {"greeter": BASELINE_SOURCE}


async def _select(database: Database, generation: int, packages: tuple[InstalledPackage, ...]) -> ReconcileResult:
    return await reconcile_installed(database, InstalledSelection(generation, packages), RevisionTestRuntime(), _GreeterReader())


@pytest_asyncio.fixture
async def installed(catalog_database: Database) -> UUID:
    await _select(catalog_database, 1, (_PACKAGE,))
    connector, = await DatabaseManagedConnectorCatalogStore(catalog_database).list_connectors()
    await save_settings(catalog_database, connector.connector_id, SAVED_VALUES)
    identity = sdk_permission_id(connector.connector_id)
    publication = await create_connector_publishing_store(catalog_database)
    await publication.publish_connector(identity)
    activation = await create_capability_activation_store(catalog_database)
    await activation.set_status(CapabilityRef("sdk", identity, "tool", "greet"), ActivationStatus.ENABLED)
    return connector.connector_id


async def test_selection_events_withdraw_and_restore_the_same_ready_tool(catalog_database: Database, installed: UUID) -> None:
    projection = DatabaseSdkProjection(catalog_database, configuration_targets(catalog_database))
    stream = DatabaseEventStream(catalog_database)
    original, = await projection.read_capabilities()
    assert original.connector_id == installed
    async with catalog_database.read_session() as session:
        admission = await read_sdk_admission(session, installed, "tool", "greet")
    assert isinstance(admission, SdkAdmission)
    last = (await stream.list_after(0, 100))[-1].sequence

    assert await _select(catalog_database, 2, ()) is ReconcileResult.APPLIED
    withdrawn, = await stream.list_after(last, 100)
    assert withdrawn.event.event_type == "connector.discovery.changed"
    assert withdrawn.event.metadata == {"connector_kind": "sdk", "connector_id": sdk_permission_id(installed)}
    assert await projection.read_capabilities() == ()
    async with catalog_database.read_session() as session:
        assert await read_sdk_admission(session, installed, "tool", "greet") is SdkIneligible.UNAVAILABLE

    assert await _select(catalog_database, 3, (_PACKAGE,)) is ReconcileResult.APPLIED
    restored, = await stream.list_after(withdrawn.sequence, 100)
    assert restored.event.event_type == withdrawn.event.event_type
    assert restored.event.metadata == withdrawn.event.metadata
    assert await projection.read_capabilities() == (original,)
    async with catalog_database.read_session() as session:
        current = await read_sdk_admission(session, installed, "tool", "greet")
    assert isinstance(current, SdkAdmission)
    assert current.pin == admission.pin
    assert current.configuration.generation != admission.configuration.generation


async def test_deselection_blocks_catalog_and_stale_configuration_writes(catalog_database: Database, installed: UUID) -> None:
    catalog = DatabaseManagedConnectorCatalogStore(catalog_database)
    initial = await catalog.read_configuration(installed)
    administration = ManagedAdministrativeInventory(catalog_database, configuration_targets(catalog_database), lambda: True)
    listing, = await administration.list_connectors()
    assert listing.ready and listing.revision_enabled and listing.available_actions == ("configure", "unpublish")
    assert listing.connector.status == "published"
    assert listing.connector == initial.connector == await catalog.read_summary(installed)
    assert isinstance(initial.connector.origin, InstalledOrigin)
    assert initial.connector.origin.key.name == _PACKAGE.name
    assert (await catalog.read_permission_target(installed)).capabilities.identities == {("tool", "greet"), ("tool", "disabled")}
    async with catalog_database.read_session() as session:
        prepared = await prepare_configuration_in_session(
            session, installed, {"workspace": "stale"}, expected_revision=initial.revision,
            expected_active_revision_id=UUID(initial.active_revision_id), changes=(), targets=configuration_targets(catalog_database),
        )
    checked = await validate_candidate(prepared, valid_settings)

    await _select(catalog_database, 2, ())

    assert await administration.list_connectors() == ()
    with pytest.raises(ManagedConnectorNotFound):
        await administration.read_summary(installed)
    assert await catalog.list_connectors() == ()
    assert await catalog.list_permission_targets() == ()
    with pytest.raises(ManagedConnectorNotFound):
        await catalog.read_summary(installed)
    with pytest.raises(ManagedConnectorNotFound):
        await catalog.read_permission_target(installed)
    with pytest.raises(ManagedConnectorNotFound):
        await catalog.read_inventory(installed)
    with pytest.raises(ManagedConnectorNotFound):
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)
    async with catalog_database.read_session() as session:
        with pytest.raises(ManagedConnectorNotFound):
            await require_managed_permission_target(session, sdk_permission_id(installed))

    await _select(catalog_database, 3, (_PACKAGE,))
    with pytest.raises(StaleConfiguration):
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)
    assert (await catalog.read_configuration(installed)).configuration == initial.configuration
    restored = await administration.read_summary(installed)
    assert restored.ready and restored.connector.status == "published"


async def test_installed_lineage_cannot_be_prepared_for_deletion(catalog_database: Database, installed: UUID) -> None:
    deletion = ConnectorDeletion(catalog_database)
    assert await deletion.prepare("sdk", sdk_permission_id(installed)) is DeletionRejected.MISSING


async def test_lost_active_pin_never_falls_back_to_installed_submission(catalog_database: Database, installed: UUID) -> None:
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(MANAGED_ACTIVE_REVISION_TABLE, DeleteQuery(Equals(ACTIVE_REVISION_CONNECTOR_ID, str(installed))))

    projection = DatabaseSdkProjection(catalog_database, configuration_targets(catalog_database))
    assert await projection.read_capabilities() == ()
    assert not await DatabaseManagedSdkReadinessStore(catalog_database).is_ready(installed)
    administration = ManagedAdministrativeInventory(catalog_database, configuration_targets(catalog_database), lambda: True)
    summary = await administration.read_summary(installed)
    assert summary.connector.status == "published" and not summary.ready
    assert summary.available_actions == ("unpublish",) and not summary.revision_enabled
    async with catalog_database.read_session() as session:
        assert await read_sdk_admission(session, installed, "tool", "greet") is SdkIneligible.UNAVAILABLE
    with pytest.raises(PinnedSdkSourceUnavailable):
        await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_bundle(installed)
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(installed)
