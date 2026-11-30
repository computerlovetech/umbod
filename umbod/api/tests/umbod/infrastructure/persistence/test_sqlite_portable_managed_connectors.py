import sqlite3
from asyncio import gather
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.core.connectors.portable.drafts import DraftAuthor, DraftReceipt
from umbod.core.connectors.portable.managed import (
    DatabaseManagedConnectorStore, ManagedSubmissionConflict, ManagedSubmissionWriteUnconfirmed,
)
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedToolInventoryAvailable, ManagedToolInventoryKeysOnly, ManagedToolInventoryUnavailable,
)
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.models import InactiveConnectorSnapshot, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.ports import ManagedConnectorNotFound, ManagedConnectorStore, ManagedSubmissionMissing
from umbod.core.connectors.portable.managed.schema import (
    MANAGED_CONNECTOR_TABLE,
    MANAGED_SUBMISSION_ACTOR_TABLE,
    MANAGED_TOOL_CATALOG_TABLE,
    SUBMISSION_ACTOR_DRAFT_ID,
    ManagedConnectorRow,
    ManagedStoredTools,
    ManagedSubmissionActorRow,
    ManagedToolCatalogRow,
)
from umbod.core.persistence import AllFields, Database, Equals, InsertCommand, Query, TransactionMode, Unordered
from umbod.infrastructure.connections import UnpooledConnectionProvider
from umbod.infrastructure.connections.sqlite import SQLiteConnectionDriver
from umbod.infrastructure.persistence.sqlite.database import SQLiteDatabase


async def _read_submission_actor(database: Database, revision: DraftReceipt) -> ManagedSubmissionActorRow | None:
    async with database.read_session() as session:
        return await session.find_one(
            MANAGED_SUBMISSION_ACTOR_TABLE,
            Query(Equals(SUBMISSION_ACTOR_DRAFT_ID, str(revision.draft_id)), AllFields(), Unordered()),
        )


def _new_submission(submitter: DraftAuthor) -> PortableConnectorSubmission:
    return PortableConnectorSubmission(
        revision=DraftReceipt(uuid4(), uuid4(), "a" * 64),
        profile_id="validation-profile",
        snapshot=InactiveConnectorSnapshot(
            declared_connector_id="probe", display_name="Probe", description="Inactive probe",
            tools=(PortableToolDescription(operation_name="probe", description="Probe", input_schema={}),),
            configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
        ),
        submitted_by=submitter,
    )


@pytest.mark.asyncio
async def test_managed_submission_is_atomic_and_survives_runtime_reopen(tmp_path: Path) -> None:
    path = tmp_path / "portable.sqlite"
    submitter = DraftAuthor("https://issuer.example", "original-admin")
    submission = _new_submission(submitter)
    retry = replace(submission, submitted_by=DraftAuthor("https://other.example", "other-admin"))
    competing_revision = replace(retry, revision=replace(retry.revision, revision_id=uuid4()))
    independent_draft = replace(submission, revision=replace(submission.revision, draft_id=uuid4(), revision_id=uuid4()))
    first_runtime = await prepared_sqlite_runtime(path)
    second_runtime = await prepared_sqlite_runtime(path)
    try:
        store: ManagedConnectorStore = DatabaseManagedConnectorStore(first_runtime.database)
        concurrent_store: ManagedConnectorStore = DatabaseManagedConnectorStore(second_runtime.database)
        first, repeated = await gather(store.submit(submission), concurrent_store.submit(submission))
        assert first == repeated
        assert first.status == "inactive"
        assert await store.find_submission(submission.revision) == first
        with pytest.raises(ManagedSubmissionConflict):
            await concurrent_store.submit(competing_revision)
        distinct = await concurrent_store.submit(independent_draft)
        assert distinct.connector_id != first.connector_id
    finally:
        await second_runtime.shutdown()
        await first_runtime.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        store = DatabaseManagedConnectorStore(reopened.database)
        assert await store.find_submission(submission.revision) == first
        assert await store.find_submission(independent_draft.revision) == distinct
        assert await store.submit(retry) == first
        assert await _read_submission_actor(reopened.database, submission.revision) == ManagedSubmissionActorRow(
            draft_id=str(submission.revision.draft_id), issuer=submitter.issuer, subject=submitter.subject,
        )
        catalog = DatabaseManagedConnectorCatalogStore(reopened.database)
        assert await catalog.read_tool_inventory(first.connector_id) == ManagedToolInventoryAvailable(submission.snapshot.tools)
        assert (await catalog.read_permission_target(first.connector_id)).tool_keys == ("probe",)
        with pytest.raises(ManagedSubmissionConflict):
            await store.find_submission(competing_revision.revision)
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_catalog_write_failure_rolls_back_managed_pin_and_submission_actor(tmp_path: Path) -> None:
    path = tmp_path / "portable.sqlite"
    runtime = await prepared_sqlite_runtime(path)
    try:
        store = DatabaseManagedConnectorStore(runtime.database)
        submission = _new_submission(DraftAuthor("https://issuer.example", "admin"))
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER reject_tool_catalog BEFORE INSERT ON portable_managed_tool_catalogs "
                "BEGIN SELECT RAISE(ABORT, 'catalog rejected'); END"
            )

        with pytest.raises(ManagedSubmissionWriteUnconfirmed):
            await store.submit(submission)

        assert await store.find_submission(submission.revision) is ManagedSubmissionMissing.NOT_SUBMITTED
        assert await _read_submission_actor(runtime.database, submission.revision) is None
    finally:
        await runtime.shutdown()


async def _seed_prechange_submission(
    path: Path, connector_id: UUID, revision: DraftReceipt, configuration_schema: str, keys_saved: bool,
) -> None:
    driver = SQLiteConnectionDriver(str(path), create_parent_dirs=True)
    database = SQLiteDatabase(UnpooledConnectionProvider(driver.connect, driver.close))
    await database.ensure_schema((MANAGED_CONNECTOR_TABLE, MANAGED_TOOL_CATALOG_TABLE))
    row = ManagedConnectorRow(
        draft_id=str(revision.draft_id), connector_id=str(connector_id), revision_id=str(revision.revision_id),
        source_sha256=revision.source_sha256, profile_id="legacy-profile", status="inactive",
        declared_connector_id="probe", display_name="Probe", description="Inactive probe",
        configuration_schema_json=configuration_schema,
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=row))
        if keys_saved:
            await session.insert(MANAGED_TOOL_CATALOG_TABLE, InsertCommand(row=ManagedToolCatalogRow(
                connector_id=str(connector_id), tool_keys=ManagedStoredTools(["pinned_tool"]),
            )))


@pytest.mark.parametrize("keys_saved", [False, True])
@pytest.mark.asyncio
async def test_upgraded_submission_requires_the_pinned_revision_to_recover_tool_descriptions(tmp_path: Path, keys_saved: bool) -> None:
    path = tmp_path / "portable.sqlite"
    connector_id = uuid4()
    revision = DraftReceipt(uuid4(), uuid4(), "a" * 64)
    configuration_schema = '{"additionalProperties":false,"properties":{},"type":"object"}'
    await _seed_prechange_submission(path, connector_id, revision, configuration_schema, keys_saved)
    runtime = await prepared_sqlite_runtime(path)
    try:
        database = runtime.database
        catalog = DatabaseManagedConnectorCatalogStore(database)
        store = DatabaseManagedConnectorStore(database)
        submission = PortableConnectorSubmission(
            revision, "validation-profile", InactiveConnectorSnapshot(
                declared_connector_id="probe", display_name="Probe", description="Inactive probe",
                configuration_schema_json=configuration_schema,
                tools=(PortableToolDescription(operation_name="pinned_tool", description="Probe", input_schema={}),),
            ),
            submitted_by=DraftAuthor("https://issuer.example", "repair-admin"),
        )

        assert await store.find_submission(revision) is ManagedSubmissionMissing.TOOL_CATALOG_NOT_SAVED
        inventory = await catalog.read_tool_inventory(connector_id)
        if keys_saved:
            assert inventory == ManagedToolInventoryKeysOnly(("pinned_tool",))
            assert (await catalog.read_permission_target(connector_id)).tool_keys == ("pinned_tool",)
        else:
            assert inventory is ManagedToolInventoryUnavailable.NOT_SAVED
            with pytest.raises(ManagedConnectorNotFound):
                await catalog.read_permission_target(connector_id)
        with pytest.raises(ManagedSubmissionConflict):
            await store.submit(replace(submission, revision=replace(revision, revision_id=uuid4())))

        receipt = await store.submit(submission)

        assert receipt.connector_id == connector_id
        assert receipt.status == "inactive"
        assert await store.submit(submission) == receipt
        assert await _read_submission_actor(database, revision) is None
        assert await catalog.read_tool_inventory(connector_id) == ManagedToolInventoryAvailable(submission.snapshot.tools)
        assert (await catalog.read_permission_target(connector_id)).tool_keys == ("pinned_tool",)
    finally:
        await runtime.shutdown()
