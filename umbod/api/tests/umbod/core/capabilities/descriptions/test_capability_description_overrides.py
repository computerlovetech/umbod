from umbod.core.capabilities.descriptions.factories import (
    ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory,
)
from umbod.core.capabilities.descriptions.stores.schema import (
    CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
)
from umbod.core.capabilities.descriptions.stores.service import (
    ConnectorCapabilityDescriptionOverrideStoreService,
)
from tests.persistence_runtime import prepared_inmemory_runtime
from collections.abc import AsyncIterator
import asyncio
from umbod.core.persistence import Database
import pytest
import pytest_asyncio
from pydantic import ValidationError
from umbod.core.capabilities.descriptions import ClearCapabilityDescriptionOverride, ConnectorCapabilityDescriptionKey, ConnectorKindMismatchError, ConnectorCapabilityDescriptionOverrideStore, OverrideRevisionConflictError, OverriddenCapabilityDescription, SetCapabilityDescriptionOverride, SystemCapabilityDescription

@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.fixture
def store(database: Database) -> ConnectorCapabilityDescriptionOverrideStore:
    return ConnectorCapabilityDescriptionOverrideStoreService(database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE)

def _key() -> ConnectorCapabilityDescriptionKey:
    return ConnectorCapabilityDescriptionKey(kind='downstream_mcp', connector_id='weather')

def _connector_key(kind: str, connector_id: str) -> ConnectorCapabilityDescriptionKey:
    return ConnectorCapabilityDescriptionKey(kind=kind, connector_id=connector_id)

@pytest.mark.asyncio
async def test_missing_override_is_system_revision_zero(store: ConnectorCapabilityDescriptionOverrideStore) -> None:
    assert await store.get(_key()) == SystemCapabilityDescription(key=_key(), revision=0)

@pytest.mark.asyncio
async def test_set_replace_clear_and_set_after_clear(store: ConnectorCapabilityDescriptionOverrideStore) -> None:
    first = await store.set(SetCapabilityDescriptionOverride(key=_key(), description=' first ', expected_revision=0))
    assert first == OverriddenCapabilityDescription(key=_key(), description='first', revision=1)
    second = await store.set(SetCapabilityDescriptionOverride(key=_key(), description='second', expected_revision=1))
    assert second.revision == 2
    cleared = await store.clear(ClearCapabilityDescriptionOverride(key=_key(), expected_revision=2))
    assert cleared == SystemCapabilityDescription(key=_key(), revision=3)
    third = await store.set(SetCapabilityDescriptionOverride(key=_key(), description='third', expected_revision=3))
    assert third.revision == 4

@pytest.mark.asyncio
async def test_stale_set_and_clear_are_rejected(store: ConnectorCapabilityDescriptionOverrideStore) -> None:
    await store.set(SetCapabilityDescriptionOverride(key=_key(), description='first', expected_revision=0))
    with pytest.raises(OverrideRevisionConflictError):
        await store.set(SetCapabilityDescriptionOverride(key=_key(), description='stale', expected_revision=0))
    with pytest.raises(OverrideRevisionConflictError):
        await store.clear(ClearCapabilityDescriptionOverride(key=_key(), expected_revision=0))

@pytest.mark.asyncio
async def test_connector_kind_mismatch_is_rejected(store: ConnectorCapabilityDescriptionOverrideStore) -> None:
    identity = 'sdk:fc69d14b-efc8-4239-8aa1-634785fb7880'
    key = _connector_key('downstream_mcp', identity)
    await store.set(SetCapabilityDescriptionOverride(key=key, description='first', expected_revision=0))
    with pytest.raises(ConnectorKindMismatchError):
        await store.get(_connector_key('sdk', identity))

@pytest.mark.asyncio
async def test_batch_lookup_preserves_missing_and_persisted_states(store: ConnectorCapabilityDescriptionOverrideStore) -> None:
    await store.set(SetCapabilityDescriptionOverride(key=_key(), description='first', expected_revision=0))
    missing = _connector_key('downstream_mcp', 'other')
    assert await store.get_many((_key(), missing)) == (OverriddenCapabilityDescription(key=_key(), description='first', revision=1), SystemCapabilityDescription(key=missing, revision=0))

@pytest.mark.parametrize('description', ['', '   ', 'a' * 301, 'bad\ntext', 'Not\x85plain'])
def test_description_validation_boundaries(description: str) -> None:
    with pytest.raises(ValidationError):
        SetCapabilityDescriptionOverride(key=_key(), description=description, expected_revision=0)

def test_description_accepts_300_characters() -> None:
    command = SetCapabilityDescriptionOverride(key=_key(), description='a' * 300, expected_revision=0)
    assert len(command.description) == 300

@pytest.mark.asyncio
async def test_configured_factory_returns_one_store_during_concurrent_initialization(database: Database) -> None:
    factory = ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database)
    (first, second) = await asyncio.gather(factory.create(), factory.create())
    assert first is second

@pytest.mark.asyncio
async def test_store_instances_reject_stale_revision(database: Database) -> None:
    first = ConnectorCapabilityDescriptionOverrideStoreService(database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE)
    second = ConnectorCapabilityDescriptionOverrideStoreService(database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE)
    await first.set(SetCapabilityDescriptionOverride(key=_key(), description='first', expected_revision=0))
    with pytest.raises(OverrideRevisionConflictError):
        await second.set(SetCapabilityDescriptionOverride(key=_key(), description='second', expected_revision=0))
