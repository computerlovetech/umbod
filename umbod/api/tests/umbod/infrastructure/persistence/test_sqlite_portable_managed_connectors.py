import sqlite3
from asyncio import gather
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from umbod.core.activation import ActivationStatus
from umbod.core.capabilities.descriptions import CapabilityDescriptionTargetNotFoundError, ConnectorCapabilityDescriptionKey, SetCapabilityDescriptionOverride
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, PortableConnectorDrafts
from umbod.core.connectors.portable.managed import (
    DatabaseManagedConnectorStore, ManagedSubmissionConflict, ManagedSubmissionWriteUnconfirmed,
)
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedToolInventoryAvailable,
)
from umbod.core.connectors.portable.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.deletion_store import DatabaseManagedConnectorDeletion
from umbod.core.connectors.portable.managed.models import InactiveConnectorSnapshot, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.ports import ManagedConnectorNotFound, ManagedConnectorStore, ManagedSubmissionMissing
from umbod.core.connectors.portable.managed.schema import MANAGED_SUBMISSION_ACTOR_TABLE, SUBMISSION_ACTOR_DRAFT_ID, ManagedSubmissionActorRow
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.tools.configuration_mutation import ConnectorToolActivationChange, ConnectorToolConfigurationMutation
from umbod.core.invocation.tools.database_configuration_mutation import DatabaseConnectorToolConfigurationMutationAdapter
from umbod.core.messaging import DatabaseEventStream
from umbod.core.permissions.domain import ConnectorCapabilityRef, SaveGroupPermissionsRequest
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import AllFields, Database, Equals, Query, Unordered


async def _read_submission_actor(database: Database, revision: DraftReceipt) -> ManagedSubmissionActorRow | None:
    async with database.read_session() as session:
        return await session.find_one(
            MANAGED_SUBMISSION_ACTOR_TABLE,
            Query(Equals(SUBMISSION_ACTOR_DRAFT_ID, str(revision.draft_id)), AllFields(), Unordered()),
        )


async def _new_submission(database: Database, submitter: DraftAuthor, source: str) -> PortableConnectorSubmission:
    drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
    return PortableConnectorSubmission(
        revision=await drafts.create(AdministratorDraftAuthor(submitter), source),
        profile_id="validation-profile",
        snapshot=InactiveConnectorSnapshot(
            declared_connector_id="probe", display_name="Probe", description="Inactive probe",
            capability_description="Run an offline probe",
            tools=(PortableToolDescription(operation_name="probe", description="Probe", input_schema={}),),
            configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
        ),
        submitted_by=submitter,
    )


@pytest.mark.asyncio
async def test_managed_submission_is_atomic_and_survives_runtime_reopen(tmp_path: Path) -> None:
    path = tmp_path / "portable.sqlite"
    submitter = DraftAuthor("https://issuer.example", "original-admin")
    first_runtime = await prepared_sqlite_runtime(path)
    second_runtime = await prepared_sqlite_runtime(path)
    try:
        submission = await _new_submission(first_runtime.database, submitter, "probe")
        retry = replace(submission, submitted_by=DraftAuthor("https://other.example", "other-admin"))
        competing_revision = replace(retry, revision=replace(retry.revision, revision_id=uuid4()))
        independent_draft = await _new_submission(first_runtime.database, submitter, "another probe")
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
        assert await DatabaseManagedCapabilityDescriptionReader(reopened.database).read(first.connector_id) == submission.snapshot.capability_description
        with pytest.raises(ManagedSubmissionConflict):
            await store.find_submission(competing_revision.revision)
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_managed_deletion_preserves_draft_revisions_and_releases_the_submission(tmp_path: Path) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "portable.sqlite")
    try:
        database = runtime.database
        author = DraftAuthor("https://issuer.example", "admin")
        draft_author = AdministratorDraftAuthor(author)
        submission = await _new_submission(database, author, "probe")
        original = submission.revision
        drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
        revised = await drafts.save_revision(draft_author, original.draft_id, original.revision_id, "revised probe")
        store = DatabaseManagedConnectorStore(database)
        managed = await store.submit(submission)

        await DatabaseManagedConnectorDeletion(database).delete(managed.connector_id)

        assert await store.find_submission(original) is ManagedSubmissionMissing.NOT_SUBMITTED
        assert await _read_submission_actor(database, original) is None
        original_source = await drafts.read_revision(draft_author, original.draft_id, original.revision_id)
        revised_source = await drafts.read_revision(draft_author, revised.draft_id, revised.revision_id)
        assert original_source.source == "probe"
        assert revised_source.source == "revised probe"
        events = await DatabaseEventStream(database).list_after(0, 10)
        (deleted,) = events
        assert deleted.event.event_type == "connector.discovery.changed"
        assert deleted.event.metadata == {
            "connector_kind": "portable", "connector_id": portable_permission_id(managed.connector_id),
        }
        replacement = await store.submit(replace(submission, revision=revised))
        assert replacement.connector_id != managed.connector_id
        assert replacement.revision_id == revised.revision_id
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_writes_admitted_before_deletion_cannot_recreate_connector_state(tmp_path: Path) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "portable.sqlite")
    try:
        database = runtime.database
        submission = await _new_submission(database, DraftAuthor("https://issuer.example", "admin"), "probe")
        managed = await DatabaseManagedConnectorStore(database).submit(submission)
        connector_id = portable_permission_id(managed.connector_id)
        grants = await create_group_permission_store(database)
        overrides = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
        settings = DatabaseConnectorToolConfigurationMutationAdapter(database)

        await DatabaseManagedConnectorDeletion(database).delete(managed.connector_id)

        with pytest.raises(ManagedConnectorNotFound):
            await grants.save_group_permissions(SaveGroupPermissionsRequest("group", (connector_id,), ()))
        with pytest.raises(ManagedConnectorNotFound):
            await grants.save_group_permissions(SaveGroupPermissionsRequest(
                "group", (), (ConnectorCapabilityRef(connector_id, "tool", "probe"),),
            ))
        with pytest.raises(ManagedConnectorNotFound):
            await settings.apply(ConnectorToolConfigurationMutation(
                connector_kind="portable", connector_id=connector_id, operation_names=("probe",),
                activation_changes=(ConnectorToolActivationChange(operation_name="probe", status=ActivationStatus.ENABLED),),
            ))
        with pytest.raises(CapabilityDescriptionTargetNotFoundError):
            await overrides.set(SetCapabilityDescriptionOverride(
                key=ConnectorCapabilityDescriptionKey(kind="portable", connector_id=connector_id),
                description="A stale override", expected_revision=0,
            ))
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_catalog_write_failure_rolls_back_managed_pin_and_submission_actor(tmp_path: Path) -> None:
    path = tmp_path / "portable.sqlite"
    runtime = await prepared_sqlite_runtime(path)
    try:
        store = DatabaseManagedConnectorStore(runtime.database)
        submission = await _new_submission(runtime.database, DraftAuthor("https://issuer.example", "admin"), "probe")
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
