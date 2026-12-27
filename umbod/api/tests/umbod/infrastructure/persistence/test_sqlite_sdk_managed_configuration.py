from pathlib import Path

import pytest

from tests.support.sdk_configuration import save_settings
from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, SdkConnectorDrafts
from umbod.core.connectors.sdk.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.catalog import SdkConnectorCatalog
from umbod.core.connectors.sdk.managed.catalog_models import (
    ManagedConnectorConfiguration,
    SavedConfiguration,
    UnsavedConfiguration,
)
from umbod.core.connectors.sdk.managed.catalog_store import (
    DatabaseManagedConnectorCatalogStore,
)
from umbod.core.connectors.sdk.managed.models import (
    InactiveConnectorSnapshot,
    ManagedConnectorReceipt,
    SdkConnectorSubmission,
)
from umbod.core.persistence import Database


@pytest.mark.asyncio
async def test_verified_submission_keeps_reviewed_values_after_reopen(tmp_path: Path) -> None:
    path = tmp_path / "sdk.sqlite"
    runtime = await prepared_sqlite_runtime(path)
    try:
        latest = await _save_submission(runtime.database)
    finally:
        await runtime.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        catalog = SdkConnectorCatalog(DatabaseManagedConnectorCatalogStore(reopened.database))
        loaded = await catalog.read_configuration(latest.connector.connector_id)
        assert loaded == latest
        assert isinstance(loaded.configuration, SavedConfiguration)
        assert loaded.configuration.values["enabled"] is False
        assert type(loaded.configuration.values["count"]) is int
        assert type(loaded.configuration.values["factor"]) is float
        assert loaded.connector.configured
        assert loaded.connector.status == "draft"
        assert await catalog.list_connectors() == (loaded.connector,)
    finally:
        await reopened.shutdown()


async def _save_submission(database: Database) -> ManagedConnectorConfiguration:
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    author = DraftAuthor("https://issuer.example", "repair-admin")
    revision = await drafts.create(AdministratorDraftAuthor(author), "probe")
    assert isinstance(revision, DraftReceipt)
    submission = SdkConnectorSubmission(
        revision=revision,
        profile_id="validation-profile",
        snapshot=InactiveConnectorSnapshot(
            declared_connector_id="probe",
            display_name="Probe",
            capability_description="Read configured probe results",
            capabilities=tool_capabilities("probe", "Probe", {}),
            description="Inactive probe",
            configuration_schema_json=(
                '{"additionalProperties":false,"properties":{"workspace":{"type":"string","minLength":1},'
                '"count":{"type":"integer"},"enabled":{"type":"boolean"},"factor":{"type":"number"},'
                '"label":{"type":"string"},"alias":{"type":"string"}},"required":["workspace"],"type":"object"}'
            ),
            targets=http_inventory(),
        ),
        submitted_by=author,
    )
    store = DatabaseManagedConnectorStore(database)
    receipt = await store.submit(submission)
    assert isinstance(receipt, ManagedConnectorReceipt)
    catalog = SdkConnectorCatalog(DatabaseManagedConnectorCatalogStore(database))
    original = await catalog.read_configuration(receipt.connector_id)
    assert original.configuration is UnsavedConfiguration.NOT_SAVED
    assert await catalog.list_connectors() == (original.connector,)

    await save_settings(database, receipt.connector_id, {"workspace": "demo", "alias": "old"})
    reviewed = {"workspace": "reviewed", "count": 0, "enabled": False, "factor": 1.0, "label": ""}
    latest = await save_settings(database, receipt.connector_id, reviewed)
    assert await store.submit(submission) == receipt
    assert isinstance(latest, ManagedConnectorConfiguration)
    assert latest.configuration == SavedConfiguration(reviewed)
    assert latest.fields == original.fields
    return latest


@pytest.mark.asyncio
async def test_empty_configuration_is_configured_when_schema_has_no_required_fields(
    tmp_path: Path,
) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "sdk.sqlite")
    try:
        author = DraftAuthor("https://issuer.example", "submitter")
        drafts = SdkConnectorDrafts(DatabaseDraftStore(runtime.database))
        revision = await drafts.create(AdministratorDraftAuthor(author), "probe")
        receipt = await DatabaseManagedConnectorStore(runtime.database).submit(
            SdkConnectorSubmission(
                revision=revision,
                profile_id="validation-profile",
                snapshot=InactiveConnectorSnapshot(
                    declared_connector_id="empty_probe",
                    display_name="Empty probe",
                    capability_description="Read probe results",
                    capabilities=tool_capabilities("probe", "Probe", {}),
                    description="Inactive probe",
                    configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
                    targets=http_inventory(),
                ),
                submitted_by=author,
            )
        )
        catalog = SdkConnectorCatalog(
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
