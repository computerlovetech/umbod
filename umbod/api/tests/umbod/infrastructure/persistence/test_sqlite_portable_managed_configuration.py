from pathlib import Path
from uuid import uuid4

import pytest

from tests.support.portable_configuration import save_settings
from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.portable_inventory import http_inventory
from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, PortableConnectorDrafts
from umbod.core.connectors.portable.drafts.schema import PORTABLE_CONNECTOR_DRAFT_TABLES
from umbod.core.connectors.portable.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.managed.catalog import PortableConnectorCatalog
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedConnectorConfiguration,
    SavedConfiguration,
    UnsavedConfiguration,
)
from umbod.core.connectors.portable.managed.catalog_store import (
    DatabaseManagedConnectorCatalogStore,
)
from umbod.core.connectors.portable.managed.models import (
    InactiveConnectorSnapshot,
    ManagedConnectorReceipt,
    PortableConnectorSubmission,
)
from umbod.core.connectors.portable.managed.schema import MANAGED_CONNECTOR_TABLE, ManagedConnectorRow
from umbod.core.persistence import InsertCommand, TransactionMode
from umbod.infrastructure.connections import UnpooledConnectionProvider
from umbod.infrastructure.connections.sqlite import SQLiteConnectionDriver
from umbod.infrastructure.persistence.sqlite.database import SQLiteDatabase


@pytest.mark.asyncio
async def test_pre_configuration_database_keeps_submissions_and_new_values_after_reopen(
    tmp_path: Path,
) -> None:
    path = tmp_path / "portable.sqlite"
    driver = SQLiteConnectionDriver(str(path), create_parent_dirs=True)
    previous_database = SQLiteDatabase(
        UnpooledConnectionProvider(driver.connect, driver.close)
    )
    await previous_database.ensure_schema((*PORTABLE_CONNECTOR_DRAFT_TABLES, MANAGED_CONNECTOR_TABLE))
    drafts = PortableConnectorDrafts(DatabaseDraftStore(previous_database))
    author = DraftAuthor("https://issuer.example", "repair-admin")
    revision = await drafts.create(AdministratorDraftAuthor(author), "probe")
    assert isinstance(revision, DraftReceipt)
    submission = PortableConnectorSubmission(
        revision=revision,
        profile_id="validation-profile",
        snapshot=InactiveConnectorSnapshot(
            declared_connector_id="probe",
            display_name="Probe",
            capability_description="Read configured probe results",
            tools=(PortableToolDescription(operation_name="probe", description="Probe", input_schema={}),),
            description="Inactive probe",
            configuration_schema_json=(
                '{"additionalProperties":false,"properties":{"workspace":{"type":"string","minLength":1},'
                '"alias":{"type":"string"}},"required":["workspace"],"type":"object"}'
            ),
            targets=http_inventory(),
        ),
        submitted_by=author,
    )
    receipt = ManagedConnectorReceipt(uuid4(), submission.revision.revision_id, "inactive")
    row = ManagedConnectorRow(
        draft_id=str(submission.revision.draft_id), connector_id=str(receipt.connector_id),
        revision_id=str(receipt.revision_id), source_sha256=submission.revision.source_sha256,
        profile_id=submission.profile_id, status=receipt.status,
        declared_connector_id=submission.snapshot.declared_connector_id,
        display_name=submission.snapshot.display_name, description=submission.snapshot.description,
        configuration_schema_json=submission.snapshot.configuration_schema_json,
    )
    async with previous_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=row))

    upgraded = await prepared_sqlite_runtime(path)
    connector_id = receipt.connector_id
    try:
        catalog = PortableConnectorCatalog(
            DatabaseManagedConnectorCatalogStore(upgraded.database)
        )
        original = await catalog.read_configuration(connector_id)
        assert original.configuration is UnsavedConfiguration.NOT_SAVED
        assert await catalog.list_connectors() == (original.connector,)

        await save_settings(upgraded.database, receipt.connector_id, {"workspace": "demo", "alias": "old"})
        latest = await save_settings(upgraded.database, receipt.connector_id, {"workspace": "reviewed"})
        resubmitted = await DatabaseManagedConnectorStore(upgraded.database).submit(
            submission
        )

        assert resubmitted == receipt
        assert isinstance(latest, ManagedConnectorConfiguration)
        assert latest.configuration == SavedConfiguration({"workspace": "reviewed"})
    finally:
        await upgraded.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        catalog = PortableConnectorCatalog(
            DatabaseManagedConnectorCatalogStore(reopened.database)
        )
        loaded = await catalog.read_configuration(connector_id)
        assert loaded == latest
        assert loaded.fields == original.fields
        assert loaded.connector.configured
        assert loaded.connector.status == "inactive"
        assert await catalog.list_connectors() == (loaded.connector,)
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_empty_configuration_is_configured_when_schema_has_no_required_fields(
    tmp_path: Path,
) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "portable.sqlite")
    try:
        author = DraftAuthor("https://issuer.example", "submitter")
        drafts = PortableConnectorDrafts(DatabaseDraftStore(runtime.database))
        revision = await drafts.create(AdministratorDraftAuthor(author), "probe")
        receipt = await DatabaseManagedConnectorStore(runtime.database).submit(
            PortableConnectorSubmission(
                revision=revision,
                profile_id="validation-profile",
                snapshot=InactiveConnectorSnapshot(
                    declared_connector_id="empty_probe",
                    display_name="Empty probe",
                    capability_description="Read probe results",
                    tools=(PortableToolDescription(operation_name="probe", description="Probe", input_schema={}),),
                    description="Inactive probe",
                    configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
                    targets=http_inventory(),
                ),
                submitted_by=author,
            )
        )
        catalog = PortableConnectorCatalog(
            DatabaseManagedConnectorCatalogStore(runtime.database)
        )
        assert isinstance(receipt, ManagedConnectorReceipt)
        await save_settings(runtime.database, receipt.connector_id, {})

        configured = await catalog.read_configuration(receipt.connector_id)
        assert configured.configuration == SavedConfiguration({})
        assert configured.connector.configured is True
        assert await catalog.list_connectors() == (configured.connector,)
    finally:
        await runtime.shutdown()
