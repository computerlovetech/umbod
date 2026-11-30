from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from messaging.models import MessagingEvent, StreamEvent
from umbod.core.connectors.portable.drafts import DraftReceipt
from umbod.core.connectors.portable.managed import (
    DatabaseManagedConnectorStore,
    DatabaseManagedPortableReadinessStore,
    PortableReadinessMissing,
    SavedConfigurationGeneration,
)
from umbod.core.connectors.portable.managed import readiness_store
from umbod.core.connectors.portable.managed.catalog import PortableConnectorCatalog
from umbod.core.connectors.portable.managed.catalog_models import ManagedConfigurationRejected
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.models import InactiveConnectorSnapshot, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConfigurationWriteUnconfirmed
from umbod.core.connectors.portable.managed.schema import (
    MANAGED_CONFIGURATION_REJECTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_READINESS_TABLE,
    MANAGED_TOOL_CATALOG_TABLE,
    ManagedConfigurationRow,
    ManagedValues,
)
from umbod.core.identity.portable import portable_permission_id
from umbod.core.messaging import EVENT_TABLE, DatabaseEventStream
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import Database, DatabaseSession, InsertCommand, ReadSession, TransactionMode
from umbod.infrastructure.persistence.inmemory.database import InMemoryDatabase


@pytest_asyncio.fixture
async def database() -> Database:
    database = InMemoryDatabase()
    await database.ensure_schema((
        MANAGED_CONNECTOR_TABLE, MANAGED_CONFIGURATION_TABLE, MANAGED_TOOL_CATALOG_TABLE, MANAGED_READINESS_TABLE,
        MANAGED_CONFIGURATION_REJECTION_TABLE, EVENT_TABLE,
    ))
    return database


async def _create_connector(database: Database) -> UUID:
    receipt = await DatabaseManagedConnectorStore(database).submit(PortableConnectorSubmission(
        revision=DraftReceipt(uuid4(), uuid4(), "a" * 64),
        profile_id="portable-profile",
        snapshot=InactiveConnectorSnapshot(
            declared_connector_id="probe",
            display_name="Probe",
            description="Offline probe",
            tools=(),
            configuration_schema_json=(
                '{"type":"object","additionalProperties":false,"properties":{"workspace":{"type":"string"}}}'
            ),
        ),
    ))
    return receipt.connector_id


async def _seed_legacy_configuration(database: Database, connector_id: UUID) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await session.insert(
            MANAGED_CONFIGURATION_TABLE,
            InsertCommand(row=ManagedConfigurationRow(connector_id=str(connector_id), configuration=ManagedValues({}))),
        )


@pytest.mark.asyncio
async def test_replacing_configuration_rotates_readiness_even_when_values_are_unchanged(database: Database) -> None:
    connector_id = await _create_connector(database)
    catalog = PortableConnectorCatalog(DatabaseManagedConnectorCatalogStore(database))
    store = DatabaseManagedPortableReadinessStore(database)
    original = await catalog.read_configuration(connector_id)
    assert await store.read_configuration_generation(connector_id) is PortableReadinessMissing.NOT_READY
    assert not await store.is_ready(connector_id)

    saved = await catalog.replace_configuration(original, {"workspace": "private configuration"})
    initial = await store.read_configuration_generation(connector_id)
    assert isinstance(initial, SavedConfigurationGeneration)
    assert await store.record_ready(connector_id, initial.generation)
    assert await store.is_ready(connector_id)
    assert await store.list_ready_connector_ids() == frozenset({connector_id})
    assert await store.read_ready_configuration(connector_id) == initial

    with pytest.raises(ManagedConfigurationRejected):
        await catalog.replace_configuration(saved, {"undeclared": "invalid"})
    assert await store.read_ready_configuration(connector_id) == initial
    await catalog.replace_configuration(saved, initial.values)

    current = await store.read_configuration_generation(connector_id)
    assert isinstance(current, SavedConfigurationGeneration)
    assert current.values == initial.values
    assert current.generation != initial.generation
    assert not await store.record_ready(connector_id, initial.generation)
    assert not await store.is_ready(connector_id)
    assert await store.read_ready_configuration(connector_id) is PortableReadinessMissing.NOT_READY
    assert await store.list_ready_connector_ids() == frozenset()
    assert await store.record_ready(connector_id, current.generation)
    assert await store.record_ready(connector_id, current.generation)
    assert await store.read_ready_configuration(connector_id) == current

    events = await DatabaseEventStream(database).list_after(0, 10)
    expected = connector_discovery_changed_event("portable", portable_permission_id(connector_id))
    assert len(events) == 4
    for record in events:
        assert record.event.model_dump(exclude={"occurred_at"}) == expected.model_dump(exclude={"occurred_at"})


@pytest.mark.asyncio
async def test_recheck_withdraws_readiness_and_fences_earlier_attempts(database: Database) -> None:
    connector_id = await _create_connector(database)
    await _seed_legacy_configuration(database, connector_id)
    store = DatabaseManagedPortableReadinessStore(database)
    first = await store.begin_configuration_check(connector_id)
    assert isinstance(first, SavedConfigurationGeneration)
    assert await store.record_ready(connector_id, first.generation)

    second = await store.begin_configuration_check(connector_id)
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
    store = DatabaseManagedPortableReadinessStore(database)
    assert await store.read_status(connector_id) == "not_configured"
    await _seed_legacy_configuration(database, connector_id)
    assert await store.read_status(connector_id) == "unchecked"
    first = await store.begin_configuration_check(connector_id)
    assert isinstance(first, SavedConfigurationGeneration)
    await store.record_rejected(connector_id, first.generation)
    assert await store.read_status(connector_id) == "rejected"

    next_check = await store.begin_configuration_check(connector_id)
    assert isinstance(next_check, SavedConfigurationGeneration)
    await store.record_rejected(connector_id, first.generation)
    assert await store.read_status(connector_id) == "unchecked"
    assert await store.record_ready(connector_id, next_check.generation)
    await store.record_rejected(connector_id, next_check.generation)
    assert await store.read_status(connector_id) == "ready"


@pytest.mark.asyncio
async def test_first_legacy_check_uses_replacement_committed_after_its_initial_read(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector_id = await _create_connector(database)
    await _seed_legacy_configuration(database, connector_id)
    catalog = PortableConnectorCatalog(DatabaseManagedConnectorCatalogStore(database))
    legacy = await catalog.read_configuration(connector_id)
    read_session = database.read_session

    @asynccontextmanager
    async def read_session_followed_by_replacement() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        monkeypatch.setattr(database, "read_session", read_session)
        await catalog.replace_configuration(legacy, {"workspace": "new"})

    monkeypatch.setattr(database, "read_session", read_session_followed_by_replacement)
    store = DatabaseManagedPortableReadinessStore(database)
    checked = await store.read_configuration_generation(connector_id)

    assert isinstance(checked, SavedConfigurationGeneration)
    assert checked.values == {"workspace": "new"}
    assert await store.read_configuration_generation(connector_id) == checked
    assert await store.read_ready_configuration(connector_id) is PortableReadinessMissing.NOT_READY


async def _unconfirmed_event(session: DatabaseSession, event: MessagingEvent) -> StreamEvent:
    await append_event_in_session(session, event)
    raise RuntimeError("Event write failed")


@pytest.mark.asyncio
async def test_discovery_event_failure_rolls_back_configuration_write(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector_id = await _create_connector(database)
    catalog = PortableConnectorCatalog(DatabaseManagedConnectorCatalogStore(database))
    original = await catalog.read_configuration(connector_id)
    existing = await catalog.replace_configuration(original, {"workspace": "current"})
    store = DatabaseManagedPortableReadinessStore(database)
    snapshot = await store.read_configuration_generation(connector_id)
    assert isinstance(snapshot, SavedConfigurationGeneration)
    assert await store.record_ready(connector_id, snapshot.generation)
    monkeypatch.setattr(readiness_store, "append_event_in_session", _unconfirmed_event)

    with pytest.raises(ManagedConfigurationWriteUnconfirmed):
        await catalog.replace_configuration(existing, {"workspace": "unsaved"})

    assert await catalog.read_configuration(connector_id) == existing
    assert await store.read_ready_configuration(connector_id) == snapshot
    assert len(await DatabaseEventStream(database).list_after(0, 10)) == 2


@pytest.mark.asyncio
async def test_discovery_event_failure_rolls_back_recorded_readiness(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector_id = await _create_connector(database)
    await _seed_legacy_configuration(database, connector_id)
    store = DatabaseManagedPortableReadinessStore(database)
    saved = await store.read_configuration_generation(connector_id)
    assert isinstance(saved, SavedConfigurationGeneration)
    monkeypatch.setattr(readiness_store, "append_event_in_session", _unconfirmed_event)

    with pytest.raises(ManagedCatalogUnavailable):
        await store.record_ready(connector_id, saved.generation)

    assert not await store.is_ready(connector_id)
    assert await store.read_configuration_generation(connector_id) == saved
    assert await DatabaseEventStream(database).list_after(0, 10) == []
