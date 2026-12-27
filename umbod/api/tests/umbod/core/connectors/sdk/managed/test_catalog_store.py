from asyncio import CancelledError
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest

from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.connectors.sdk.managed.evidence import inventory_row
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot
from umbod.core.connectors.sdk.managed.pinned_source import effective_pin
from tests.support.sdk_configuration import configuration_targets, save_settings
from umbod.core.connectors.sdk.drafts.schema import DRAFT_TABLE, REVISION_TABLE, SHARED_DRAFT_TABLE, DraftKey, DraftRow, RevisionRow
from umbod.core.connectors.sdk.managed.catalog_models import (
    ManagedInventoryUnavailable, StaleConfiguration, UnknownConfigurationFields, UnsavedConfiguration,
)
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.configuration import prepare_configuration_in_session
from umbod.core.connectors.sdk.managed.ports import (
    ManagedCatalogUnavailable,
    ManagedConnectorNotFound,
)
from umbod.core.connectors.sdk.managed.schema import (
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_INVENTORY_TABLE,
    ManagedActiveRevision,
    ManagedCapabilityDescriptionRow,
    ManagedConfigurationRow,
    ManagedConnectorKey,
    ManagedConnectorRow,
    ManagedInventoryRow,
    ManagedValues,
)
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    InsertCommand,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    ReadSession,
    TransactionMode,
    UpsertCommand,
)


type CatalogOperation = Callable[[DatabaseManagedConnectorCatalogStore, UUID], Awaitable[object]]

_READ_OPERATIONS = (
    pytest.param(DatabaseManagedConnectorCatalogStore.read_inventory, id="tool-inventory"),
    pytest.param(DatabaseManagedConnectorCatalogStore.read_permission_target, id="permission-target"),
    pytest.param(DatabaseManagedConnectorCatalogStore.read_configuration, id="configuration"),
    pytest.param(DatabaseManagedConnectorCatalogStore.require_connector, id="require-connector"),
    pytest.param(DatabaseManagedConnectorCatalogStore.read_active_revision_id, id="active-revision-id"),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", _READ_OPERATIONS)
async def test_catalog_operations_raise_not_found_after_a_successful_lookup_of_a_missing_connector(
    catalog_database: Database, operation: CatalogOperation,
) -> None:
    with pytest.raises(ManagedConnectorNotFound):
        await operation(DatabaseManagedConnectorCatalogStore(catalog_database), uuid4())


async def _stage_settings(database: Database, connector_id: UUID, revision_id: UUID, token: str) -> None:
    async with database.read_session() as session:
        await prepare_configuration_in_session(
            session, connector_id, {}, expected_revision=token, expected_active_revision_id=revision_id,
            changes=(), targets=configuration_targets(database),
        )


@pytest.mark.asyncio
async def test_configuration_preparation_rejects_missing_connector(catalog_database: Database) -> None:
    with pytest.raises(ManagedConnectorNotFound):
        await _stage_settings(catalog_database, uuid4(), uuid4(), "0" * 64)


async def _list_permission_targets(store: DatabaseManagedConnectorCatalogStore, _connector_id: UUID) -> object:
    return await store.list_permission_targets()


_CATALOG_READS = (*_READ_OPERATIONS, pytest.param(_list_permission_targets, id="permission-targets"))


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", _CATALOG_READS)
@pytest.mark.parametrize("error_type", [PersistenceBusyError, PersistenceOperationError])
async def test_catalog_read_failure_is_not_reported_as_a_missing_connector(
    catalog_database: Database, operation: CatalogOperation, error_type: type[Exception],
    inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(error_type("Private persistence failure"))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await operation(DatabaseManagedConnectorCatalogStore(catalog_database), uuid4())

    assert not str(failure.value)
    assert failure.value.__suppress_context__


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", _CATALOG_READS)
async def test_catalog_reads_do_not_hide_unexpected_errors(
    catalog_database: Database, operation: CatalogOperation, inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(ValueError("Invalid query"))

    with pytest.raises(ValueError, match="Invalid query"):
        await operation(DatabaseManagedConnectorCatalogStore(catalog_database), uuid4())


@pytest.mark.asyncio
async def test_list_connectors_reports_saved_and_unsaved_configuration_in_display_order(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    configured = managed_connector.model_copy(update={
        "draft_id": str(uuid4()), "connector_id": str(uuid4()), "display_name": "alpha",
    })
    await _share_draft(catalog_database, managed_connector)
    await _share_draft(catalog_database, configured)
    configuration = ManagedConfigurationRow(connector_id=configured.connector_id, configuration=ManagedValues({}))
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=configured))
        await session.insert(MANAGED_CONFIGURATION_TABLE, InsertCommand(row=configuration))

    listed = await DatabaseManagedConnectorCatalogStore(catalog_database).list_connectors()

    assert tuple((row.connector_id, row.configured) for row in listed) == (
        (UUID(configured.connector_id), True),
        (UUID(managed_connector.connector_id), False),
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("managed_connector")
async def test_list_connectors_is_unavailable_on_persistence_failure(
    catalog_database: Database, inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(PersistenceOperationError("Private persistence failure"))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await DatabaseManagedConnectorCatalogStore(catalog_database).list_connectors()

    assert not str(failure.value)


@pytest.mark.asyncio
async def test_list_connectors_is_unavailable_on_persisted_row_decoding_failure(
    catalog_database: Database, inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(
        PersistenceDecodingError("sdk_managed_connectors", "description", ValueError("Invalid text")),
    )

    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).list_connectors()


@pytest.mark.asyncio
async def test_list_connectors_does_not_hide_unexpected_errors(
    catalog_database: Database, inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(ValueError("Invalid query"))

    with pytest.raises(ValueError, match="Invalid query"):
        await DatabaseManagedConnectorCatalogStore(catalog_database).list_connectors()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_field, invalid_value", [("connector_id", "not a UUID"), ("status", "active")])
async def test_list_connectors_is_unavailable_when_a_row_is_invalid_even_with_a_valid_row(
    catalog_database: Database, managed_connector: ManagedConnectorRow, invalid_field: str, invalid_value: str,
) -> None:
    invalid = managed_connector.model_copy(update={"draft_id": str(uuid4()), invalid_field: invalid_value})
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=invalid))

    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).list_connectors()


@pytest.mark.asyncio
@pytest.mark.parametrize("orphaned_marker", [False, True])
async def test_catalog_does_not_infer_mcp_origin_from_an_unowned_submission(
    catalog_database: Database, managed_connector: ManagedConnectorRow, orphaned_marker: bool,
) -> None:
    if orphaned_marker:
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.insert(SHARED_DRAFT_TABLE, InsertCommand(row=DraftKey(draft_id=managed_connector.draft_id)))
    catalog = DatabaseManagedConnectorCatalogStore(catalog_database)
    assert await catalog.list_connectors() == ()
    assert await catalog.list_permission_targets() == ()
    with pytest.raises(ManagedCatalogUnavailable):
        await catalog.read_summary(UUID(managed_connector.connector_id))


@pytest.mark.asyncio
async def test_active_revision_read_is_unavailable_for_a_connector_with_an_invalid_pin(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_active_revision_id(UUID(managed_connector.connector_id))


@pytest.mark.asyncio
async def test_configuration_read_exit_failure_takes_precedence_over_a_missing_connector(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_session = catalog_database.read_session

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            try:
                yield session
            finally:
                raise PersistenceOperationError("Private read failure")

    monkeypatch.setattr(catalog_database, "read_session", failing_read_session)

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(uuid4())

    assert not str(failure.value)
    assert failure.value.__suppress_context__


_VALID_SCHEMA = '{"type":"object","properties":{},"additionalProperties":false}'


async def _update_connector(database: Database, row: ManagedConnectorRow, **changes: str) -> ManagedConnectorRow:
    updated = row.model_copy(update=changes)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(MANAGED_CONNECTOR_TABLE, UpsertCommand(key=ManagedConnectorKey(draft_id=row.draft_id), row=updated))
    return updated


@pytest.mark.asyncio
async def test_configuration_read_reports_saved_values_that_do_not_match_the_schema_as_unavailable(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    connector = await _update_connector(catalog_database, managed_connector, configuration_schema_json=_VALID_SCHEMA)
    await _pin_configuration(catalog_database, connector)
    configuration = ManagedConfigurationRow(connector_id=connector.connector_id, configuration=ManagedValues({"private": "value"}))
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CONFIGURATION_TABLE, InsertCommand(row=configuration))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(UUID(connector.connector_id))

    assert not str(failure.value)


@pytest.mark.asyncio
async def test_configuration_save_cannot_bypass_revision_check_with_empty_revision(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    connector = await _update_connector(catalog_database, managed_connector, configuration_schema_json=_VALID_SCHEMA)
    await _pin_configuration(catalog_database, connector)
    store = DatabaseManagedConnectorCatalogStore(catalog_database)
    connector_id = UUID(connector.connector_id)
    with pytest.raises(StaleConfiguration):
        await _stage_settings(catalog_database, connector_id, UUID(connector.revision_id), "")
    assert (await store.read_configuration(connector_id)).configuration is UnsavedConfiguration.NOT_SAVED


@pytest.mark.asyncio
async def test_configuration_replacement_rejects_unknown_fields_without_saving(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    connector = await _update_connector(catalog_database, managed_connector, configuration_schema_json=_VALID_SCHEMA)
    store = DatabaseManagedConnectorCatalogStore(catalog_database)
    connector_id = UUID(connector.connector_id)

    await _pin_configuration(catalog_database, connector)
    result = await save_settings(catalog_database, connector_id, {"unknown": "value"})

    assert result == UnknownConfigurationFields()

    assert (await store.read_configuration(connector_id)).configuration is UnsavedConfiguration.NOT_SAVED


@pytest.mark.asyncio
async def test_configuration_preparation_rejects_an_invalid_stored_schema(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    await _pin_configuration(catalog_database, managed_connector)
    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await _stage_settings(catalog_database, UUID(managed_connector.connector_id), UUID(managed_connector.revision_id), "0" * 64)

    assert not str(failure.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [PersistenceOperationError, RuntimeError, CancelledError])
async def test_configuration_replacement_rolls_back_if_the_transaction_does_not_finish(
    catalog_database: Database, managed_connector: ManagedConnectorRow, monkeypatch: pytest.MonkeyPatch,
    error_type: type[BaseException],
) -> None:
    connector = await _update_connector(catalog_database, managed_connector, configuration_schema_json=_VALID_SCHEMA)
    store = DatabaseManagedConnectorCatalogStore(catalog_database)
    connector_id = UUID(connector.connector_id)
    await _pin_configuration(catalog_database, connector)
    write_session = catalog_database.session

    @asynccontextmanager
    async def interrupted_write_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with write_session(mode=mode) as session:
            yield session
            raise error_type("Interrupted write")

    monkeypatch.setattr(catalog_database, "session", interrupted_write_session)

    with pytest.raises(error_type) as failure:
        await save_settings(catalog_database, connector_id, {})

    assert type(failure.value) is error_type
    assert (await store.read_configuration(connector_id)).configuration is UnsavedConfiguration.NOT_SAVED


async def _pin_configuration(database: Database, connector: ManagedConnectorRow) -> None:
    await _share_draft(database, connector)
    revision = RevisionRow(
        draft_id=connector.draft_id, revision_id=connector.revision_id, source="probe", source_sha256=connector.source_sha256,
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(REVISION_TABLE, InsertCommand(row=revision))
        snapshot = InactiveConnectorSnapshot(
            connector.declared_connector_id, connector.display_name, connector.description, connector.configuration_schema_json,
            tool_capabilities("read", "Read records", {}), "Read records", http_inventory(),
        )
        catalog = inventory_row(connector.connector_id, snapshot, effective_pin(connector.draft_id, connector))
        await session.insert(MANAGED_INVENTORY_TABLE, InsertCommand(row=catalog))
        description = ManagedCapabilityDescriptionRow(connector_id=connector.connector_id, description="Read records")
        await session.insert(MANAGED_CAPABILITY_DESCRIPTION_TABLE, InsertCommand(row=description))


async def _share_draft(database: Database, connector: ManagedConnectorRow) -> None:
    draft = DraftRow(draft_id=connector.draft_id, issuer="issuer", subject="subject", head_revision_id=connector.revision_id)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(DRAFT_TABLE, InsertCommand(row=draft))
        await session.insert(SHARED_DRAFT_TABLE, InsertCommand(row=DraftKey(draft_id=connector.draft_id)))


@pytest.mark.asyncio
async def test_permission_targets_fail_closed_for_an_invalid_connector_identifier(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    connector = await _update_connector(catalog_database, managed_connector, connector_id="invalid identifier")
    await _share_draft(catalog_database, connector)
    catalog = ManagedInventoryRow(connector_id=connector.connector_id, tool_keys={"tools": []})
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_INVENTORY_TABLE, InsertCommand(row=catalog))

    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).list_permission_targets()


@pytest.mark.asyncio
async def test_malformed_tool_evidence_does_not_expose_a_permission_target_or_inventory(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    await _share_draft(catalog_database, managed_connector)
    catalog = ManagedInventoryRow(connector_id=managed_connector.connector_id, tool_keys={"tools": "invalid"})
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_INVENTORY_TABLE, InsertCommand(row=catalog))
    store = DatabaseManagedConnectorCatalogStore(catalog_database)

    assert await store.list_permission_targets() == ()
    assert await store.read_inventory(UUID(managed_connector.connector_id)) is ManagedInventoryUnavailable.NOT_SAVED


@pytest.mark.asyncio
@pytest.mark.parametrize("active_is_valid", [True, False])
async def test_active_revision_read_checks_the_selected_revision_identity(
    catalog_database: Database, managed_connector: ManagedConnectorRow, active_is_valid: bool,
) -> None:
    await _share_draft(catalog_database, managed_connector)
    active_revision_id = str(uuid4()) if active_is_valid else "invalid revision id"
    revision = RevisionRow(
        draft_id=managed_connector.draft_id, revision_id=active_revision_id, source="not required for the digest lookup",
        source_sha256=managed_connector.source_sha256,
    )
    active = ManagedActiveRevision(
        connector_id=managed_connector.connector_id, revision_id=active_revision_id,
        source_sha256=revision.source_sha256, profile_id="profile",
    )
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(REVISION_TABLE, InsertCommand(row=revision))
        await session.insert(MANAGED_ACTIVE_REVISION_TABLE, InsertCommand(row=active))
    store = DatabaseManagedConnectorCatalogStore(catalog_database)
    connector_id = UUID(managed_connector.connector_id)

    if active_is_valid:
        assert await store.read_active_revision_id(connector_id) == UUID(active_revision_id)
    else:
        with pytest.raises(ManagedCatalogUnavailable):
            await store.read_active_revision_id(connector_id)
