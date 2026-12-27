from uuid import UUID

import pytest
import pytest_asyncio

from messaging.models import MessagingEvent, StreamEvent
from tests.support.sdk_configuration import begin_saved_check, ready_snapshot, save_settings
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, SdkConnectorDrafts
from umbod.core.connectors.sdk.drafts.schema import SDK_CONNECTOR_DRAFT_TABLES
from umbod.core.connectors.sdk.installed.schema import INSTALLATIONS
from umbod.core.connectors.sdk.managed import (
    DatabaseManagedConnectorStore,
    DatabaseManagedSdkReadinessStore,
    ManagedConnectorReceipt,
    SavedConfigurationGeneration,
)
from umbod.core.connectors.sdk.managed import readiness_store
from umbod.core.connectors.sdk.managed.catalog import SdkConnectorCatalog
from umbod.core.connectors.sdk.managed.catalog_models import UnknownConfigurationFields
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable
from umbod.core.connectors.sdk.managed.schema import (
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_READINESS_TABLE,
    SDK_MANAGED_CONNECTOR_TABLES,
    READINESS_CONNECTOR_ID,
    ManagedReadinessRow,
    ManagedConfigurationRow,
    ManagedValues,
)
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging import EVENT_TABLE, DatabaseEventStream
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import AllFields, Database, DatabaseSession, Equals, InsertCommand, PersistenceOperationError, Query, TransactionMode, Unordered
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.infrastructure.persistence.inmemory.database import InMemoryDatabase


@pytest_asyncio.fixture
async def database() -> Database:
    database = InMemoryDatabase()
    await database.ensure_schema((*SDK_CONNECTOR_DRAFT_TABLES, *SDK_MANAGED_CONNECTOR_TABLES, INSTALLATIONS, EVENT_TABLE, PUBLICATION_STATE_TABLE))
    return database


async def _create_connector(database: Database) -> UUID:
    author = DraftAuthor("https://issuer.example", "submitter")
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    revision = await drafts.create(AdministratorDraftAuthor(author), "probe")
    receipt = await DatabaseManagedConnectorStore(database).submit(SdkConnectorSubmission(
        revision=revision,
        profile_id="sdk-profile",
        snapshot=InactiveConnectorSnapshot(
            declared_connector_id="probe",
            display_name="Probe",
            description="Offline probe",
            capability_description="Run an offline probe",
            capabilities=tool_capabilities("probe", "Probe", {}),
            configuration_schema_json=(
                '{"type":"object","additionalProperties":false,"properties":{"workspace":{"type":"string"}}}'
            ),
            targets=http_inventory(),
        ),
        submitted_by=author,
    ))
    assert isinstance(receipt, ManagedConnectorReceipt)
    return receipt.connector_id


async def _seed_configuration_without_generation(database: Database, connector_id: UUID) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await session.insert(
            MANAGED_CONFIGURATION_TABLE,
            InsertCommand(row=ManagedConfigurationRow(connector_id=str(connector_id), configuration=ManagedValues({}))),
        )


@pytest.mark.asyncio
async def test_checked_replacement_is_ready_atomically_and_noop_keeps_its_generation(database: Database) -> None:
    connector_id = await _create_connector(database)
    store = DatabaseManagedSdkReadinessStore(database)
    assert await _saved_state(database, connector_id) is None
    assert not await store.is_ready(connector_id)

    await save_settings(database, connector_id, {"workspace": "private configuration"})
    initial = await ready_snapshot(database, connector_id)
    assert initial.values == {"workspace": "private configuration"}
    assert await store.is_ready(connector_id)

    rejected = await save_settings(database, connector_id, {"undeclared": "invalid"})
    assert rejected == UnknownConfigurationFields()
    assert await ready_snapshot(database, connector_id) == initial
    await save_settings(database, connector_id, initial.values)
    assert await ready_snapshot(database, connector_id) == initial
    changed = {"workspace": "changed"}
    await save_settings(database, connector_id, changed)

    current = await ready_snapshot(database, connector_id)
    assert current.values == changed
    assert current.generation != initial.generation
    assert not await store.record_ready(connector_id, initial.generation)
    assert await store.is_ready(connector_id)
    assert await ready_snapshot(database, connector_id) == current
    assert await store.record_ready(connector_id, current.generation)
    assert await ready_snapshot(database, connector_id) == current

    events = await DatabaseEventStream(database).list_after(0, 10)
    expected = connector_discovery_changed_event("sdk", sdk_permission_id(connector_id))
    assert len(events) == 2
    for record in events:
        assert record.event.model_dump(exclude={"occurred_at"}) == expected.model_dump(exclude={"occurred_at"})


@pytest.mark.asyncio
async def test_recheck_withdraws_readiness_and_fences_earlier_attempts(database: Database) -> None:
    connector_id = await _create_connector(database)
    await _seed_configuration_without_generation(database, connector_id)
    store = DatabaseManagedSdkReadinessStore(database)
    first = await begin_saved_check(database, connector_id)
    assert isinstance(first, SavedConfigurationGeneration)
    assert await store.record_ready(connector_id, first.generation)

    second = await begin_saved_check(database, connector_id)
    assert isinstance(second, SavedConfigurationGeneration)
    assert second.generation != first.generation
    assert not await store.is_ready(connector_id)
    assert not await store.record_ready(connector_id, first.generation)
    assert len(await DatabaseEventStream(database).list_after(0, 10)) == 2

    assert await store.record_ready(connector_id, second.generation)
    assert await store.is_ready(connector_id)
    assert len(await DatabaseEventStream(database).list_after(0, 10)) == 3


@pytest.mark.asyncio
async def test_rejected_readiness_is_only_reported_for_the_current_saved_generation(database: Database) -> None:
    connector_id = await _create_connector(database)
    store = DatabaseManagedSdkReadinessStore(database)
    assert await store.read_status(connector_id) == "not_configured"
    await _seed_configuration_without_generation(database, connector_id)
    assert await store.read_status(connector_id) == "unchecked"
    assert await _saved_state(database, connector_id) is None
    assert await DatabaseEventStream(database).list_after(0, 10) == []
    first = await begin_saved_check(database, connector_id)
    assert isinstance(first, SavedConfigurationGeneration)
    await store.record_rejected(connector_id, first.generation)
    assert await store.read_status(connector_id) == "rejected"

    next_check = await begin_saved_check(database, connector_id)
    assert isinstance(next_check, SavedConfigurationGeneration)
    await store.record_rejected(connector_id, first.generation)
    assert await store.read_status(connector_id) == "unchecked"
    assert await store.record_ready(connector_id, next_check.generation)
    await store.record_rejected(connector_id, next_check.generation)
    assert await store.read_status(connector_id) == "ready"


async def _saved_state(database: Database, connector_id: UUID) -> ManagedReadinessRow | None:
    async with database.read_session() as session:
        return await session.find_one(
            MANAGED_READINESS_TABLE, Query(Equals(READINESS_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
        )


async def _unconfirmed_event(session: DatabaseSession, event: MessagingEvent) -> StreamEvent:
    await append_event_in_session(session, event)
    raise PersistenceOperationError("Event write failed")


@pytest.mark.asyncio
async def test_discovery_event_failure_rolls_back_configuration_write(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector_id = await _create_connector(database)
    catalog = SdkConnectorCatalog(DatabaseManagedConnectorCatalogStore(database))
    await save_settings(database, connector_id, {"workspace": "current"})
    store = DatabaseManagedSdkReadinessStore(database)
    snapshot = await begin_saved_check(database, connector_id)
    assert isinstance(snapshot, SavedConfigurationGeneration)
    assert await store.record_ready(connector_id, snapshot.generation)
    monkeypatch.setattr(readiness_store, "append_event_in_session", _unconfirmed_event)

    existing = await catalog.read_configuration(connector_id)
    with pytest.raises(PersistenceOperationError):
        await save_settings(database, connector_id, {"workspace": "unsaved"})

    assert await catalog.read_configuration(connector_id) == existing
    assert await ready_snapshot(database, connector_id) == snapshot
    assert len(await DatabaseEventStream(database).list_after(0, 10)) == 3


@pytest.mark.asyncio
async def test_discovery_event_failure_rolls_back_recorded_readiness(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector_id = await _create_connector(database)
    await _seed_configuration_without_generation(database, connector_id)
    store = DatabaseManagedSdkReadinessStore(database)
    saved = await begin_saved_check(database, connector_id)
    assert isinstance(saved, SavedConfigurationGeneration)
    monkeypatch.setattr(readiness_store, "append_event_in_session", _unconfirmed_event)

    with pytest.raises(ManagedCatalogUnavailable):
        await store.record_ready(connector_id, saved.generation)

    assert not await store.is_ready(connector_id)
    assert await _saved_state(database, connector_id) == ManagedReadinessRow(
        connector_id=str(connector_id), generation=str(saved.generation), ready=False,
    )
    assert await DatabaseEventStream(database).list_after(0, 10) == []
