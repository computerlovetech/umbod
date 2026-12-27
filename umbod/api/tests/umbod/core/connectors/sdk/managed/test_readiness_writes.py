from asyncio import CancelledError
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from tests.support.sdk_configuration import begin_saved_check, save_settings
from tests.support.sdk_revision_application import AUTHOR, BASELINE_SOURCE, SAVED_VALUES, RevisionApplyScenario, RevisionTestRuntime
from umbod.core.connectors.sdk.drafts import DraftReceipt
from umbod.core.connectors.sdk.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.sdk.managed.pinned_source import EffectiveSdkPin
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable
from umbod.core.connectors.sdk.managed.readiness_ports import SdkReadinessMissing
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.schema import (
    MANAGED_READINESS_TABLE,
    ManagedReadinessRow,
)
from umbod.core.persistence import Database, DatabaseSession, InsertCommand, PersistenceOperationError, TransactionMode

pytestmark = pytest.mark.asyncio


async def test_begin_check_distinguishes_transaction_failure_from_missing_configuration(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector_id = uuid4()
    store = DatabaseManagedSdkReadinessStore(catalog_database)
    pin = EffectiveSdkPin(DraftReceipt(uuid4(), uuid4(), "0" * 64), "offline")
    assert await store.begin_configuration_check(connector_id, pin) is SdkReadinessMissing.NOT_READY
    open_session = catalog_database.session

    @asynccontextmanager
    async def failing_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            yield session
            raise PersistenceOperationError("Private transaction failure")

    monkeypatch.setattr(catalog_database, "session", failing_session)
    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await store.begin_configuration_check(connector_id, pin)
    assert str(failure.value) == ""


async def test_record_ready_distinguishes_a_corrupt_generation_from_a_stale_check(catalog_database: Database) -> None:
    connector_id = uuid4()
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_READINESS_TABLE, InsertCommand(row=ManagedReadinessRow(
            connector_id=str(connector_id), generation="private malformed generation", ready=False,
        )))

    store = DatabaseManagedSdkReadinessStore(catalog_database)
    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await store.record_ready(connector_id, uuid4())
    assert str(failure.value) == ""
    assert failure.value.__cause__ is None
    assert failure.value.__context__ is None


@pytest.mark.parametrize(("error_type", "reported_type", "reported_message"), (
    pytest.param(PersistenceOperationError, ManagedCatalogUnavailable, "", id="persistence-failure"),
    pytest.param(CancelledError, CancelledError, "transaction interrupted", id="cancellation"),
    pytest.param(ValueError, ValueError, "transaction interrupted", id="unexpected-failure"),
))
async def test_failed_transaction_exit_does_not_save_rejection(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch,
    error_type: type[BaseException], reported_type: type[BaseException], reported_message: str,
) -> None:
    scenario = RevisionApplyScenario(catalog_database, RevisionTestRuntime())
    draft = await scenario.drafts.create(AUTHOR, BASELINE_SOURCE)
    receipt = await scenario.submission.submit(AUTHOR, draft.draft_id, draft.revision_id)
    assert isinstance(receipt, ManagedConnectorReceipt)
    connector_id = receipt.connector_id
    await save_settings(catalog_database, connector_id, SAVED_VALUES)
    generation = (await begin_saved_check(catalog_database, connector_id)).generation
    open_session = catalog_database.session

    @asynccontextmanager
    async def failing_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            yield session
            raise error_type("transaction interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(catalog_database, "session", failing_session)
        store = DatabaseManagedSdkReadinessStore(catalog_database)
        with pytest.raises(reported_type) as failure:
            await store.record_rejected(connector_id, generation)
        assert str(failure.value) == reported_message

    assert await store.read_status(connector_id) == "unchecked"
    await store.record_rejected(connector_id, generation)
    assert await store.read_status(connector_id) == "rejected"
