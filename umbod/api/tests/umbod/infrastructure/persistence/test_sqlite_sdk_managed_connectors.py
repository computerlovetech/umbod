import sqlite3
from asyncio import gather
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import SecretStr

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.support.sdk_configuration import put_binding
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.connectors.sdk.managed.http_inventory import HTTP_INVENTORY, HttpCatalogEvidence
from umbod.core.capabilities.descriptions import CapabilityDescriptionTargetNotFoundError, ConnectorCapabilityDescriptionKey, SetCapabilityDescriptionOverride
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.sdk.managed.evidence import inventory_row
from umbod.core.connectors.sdk.managed.administration import ManagedCapabilityChange
from umbod.core.administrator.connector_configuration import ConfigurationRejected
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, SdkConnectorDrafts
from umbod.core.connectors.sdk.managed import (
    DatabaseManagedConnectorStore, ManagedConnectorReceipt, ManagedHttpTargetDeclaration,
    ManagedSubmissionConflict, ManagedSubmissionWriteUnconfirmed,
    PinnedTargetReader, PinnedTargets,
)
from umbod.core.connectors.sdk.managed.catalog_models import (
    ManagedInventoryAvailable,
)
from umbod.core.connectors.sdk.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.deletion_store import DatabaseManagedConnectorDeletion
from umbod.core.connectors.sdk.managed.http_authentication import BearerSdkHttp, SdkHttpAuthenticationKey
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader, EffectiveSdkPin
from umbod.core.connectors.sdk.managed.ports import (
    ManagedConnectorDeletionResult, ManagedConnectorDeletionUnconfirmed, ManagedConnectorNotFound,
    ManagedConnectorStore, ManagedSubmissionMissing,
)
from umbod.core.connectors.sdk.managed.schema import (
    MANAGED_ACTIVE_REVISION_TABLE, MANAGED_HTTP_TARGET_TABLE, MANAGED_SUBMISSION_ACTOR_TABLE,
    MANAGED_INVENTORY_TABLE, ManagedInventoryKey,
    SUBMISSION_ACTOR_DRAFT_ID, ManagedActiveRevision, ManagedSubmissionActorRow,
)
from umbod.core.identity.sdk import sdk_permission_id
from tests.support.administrator_configuration import policy_revisions
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.tool_exposure import ExposureDefaults
from umbod.core.administrator.connector_configuration.models import SetCapabilityActivation
from umbod.core.messaging import DatabaseEventStream
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate, ConnectorCapabilityRef, ConnectorPermissionPatch, ConnectorPermissionPatchFailure, ConnectorPermissionUpdate,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import AllFields, Database, Equals, InsertCommand, NoFilter, Query, TransactionMode, Unordered, UpsertCommand


_ISSUE_TRACKER = ManagedHttpTargetDeclaration(target_id="tracker", description="Read issues")
_PROJECT_DIRECTORY = ManagedHttpTargetDeclaration(target_id="projects", description="Find projects")


async def _read_submission_actor(database: Database, revision: DraftReceipt) -> ManagedSubmissionActorRow | None:
    async with database.read_session() as session:
        return await session.find_one(
            MANAGED_SUBMISSION_ACTOR_TABLE,
            Query(Equals(SUBMISSION_ACTOR_DRAFT_ID, str(revision.draft_id)), AllFields(), Unordered()),
        )


async def _new_submission(
    database: Database, submitter: DraftAuthor, source: str, *, targets: tuple[ManagedHttpTargetDeclaration, ...] = (),
) -> SdkConnectorSubmission:
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    return SdkConnectorSubmission(
        revision=await drafts.create(AdministratorDraftAuthor(submitter), source),
        profile_id="validation-profile",
        snapshot=InactiveConnectorSnapshot(
            declared_connector_id="probe", display_name="Probe", description="Inactive probe",
            capability_description="Run an offline probe",
            targets=http_inventory(*targets),
            capabilities=tool_capabilities("probe", "Probe", {}),
            configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
        ),
        submitted_by=submitter,
    )


@pytest.mark.asyncio
async def test_managed_submission_is_atomic_and_survives_runtime_reopen(tmp_path: Path) -> None:
    path = tmp_path / "sdk.sqlite"
    submitter = DraftAuthor("https://issuer.example", "original-admin")
    first_runtime = await prepared_sqlite_runtime(path)
    second_runtime = await prepared_sqlite_runtime(path)
    try:
        submission = await _new_submission(first_runtime.database, submitter, "probe", targets=(_ISSUE_TRACKER,))
        retry = replace(
            submission, submitted_by=DraftAuthor("https://other.example", "other-admin"),
            snapshot=replace(submission.snapshot, targets=http_inventory(_PROJECT_DIRECTORY)),
        )
        drafts = SdkConnectorDrafts(DatabaseDraftStore(first_runtime.database))
        competing = await drafts.save_revision(
            AdministratorDraftAuthor(retry.submitted_by), submission.revision.draft_id, submission.revision.revision_id, "probe",
        )
        assert isinstance(competing, DraftReceipt)
        competing_revision = replace(retry, revision=competing)
        independent_draft = await _new_submission(first_runtime.database, submitter, "another probe")
        store: ManagedConnectorStore = DatabaseManagedConnectorStore(first_runtime.database)
        concurrent_store: ManagedConnectorStore = DatabaseManagedConnectorStore(second_runtime.database)
        first, repeated = await gather(store.submit(submission), concurrent_store.submit(submission))
        assert isinstance(first, ManagedConnectorReceipt)
        assert first == repeated
        assert first.status == "inactive"
        assert await store.find_submission(submission.revision) == first
        assert await concurrent_store.submit(competing_revision) is ManagedSubmissionConflict.DIFFERENT_REVISION
        distinct = await concurrent_store.submit(independent_draft)
        assert isinstance(distinct, ManagedConnectorReceipt)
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
        reader: PinnedTargetReader = DatabasePinnedSdkSourceReader(reopened.database)
        assert await reader.read_pinned_targets(first.connector_id) == PinnedTargets(
            EffectiveSdkPin(submission.revision, submission.profile_id), http_inventory(_ISSUE_TRACKER),
        )
        assert await reader.read_pinned_targets(distinct.connector_id) == PinnedTargets(
            EffectiveSdkPin(independent_draft.revision, independent_draft.profile_id), http_inventory(),
        )
        assert await _read_submission_actor(reopened.database, submission.revision) == ManagedSubmissionActorRow(
            draft_id=str(submission.revision.draft_id), issuer=submitter.issuer, subject=submitter.subject,
        )
        catalog = DatabaseManagedConnectorCatalogStore(reopened.database)
        assert await catalog.read_inventory(first.connector_id) == ManagedInventoryAvailable(
            submission.snapshot.capabilities, (HttpCatalogEvidence("", {}, {}),),
        )
        assert (await catalog.read_permission_target(first.connector_id)).capabilities.identities == {("tool", "probe")}
        assert await DatabaseManagedCapabilityDescriptionReader(reopened.database).read(first.connector_id) == submission.snapshot.capability_description
        assert await store.find_submission(competing_revision.revision) is ManagedSubmissionConflict.DIFFERENT_REVISION
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_http_authentication_metadata_and_encrypted_token_survive_sqlite_runtime_reopen(tmp_path: Path) -> None:
    path = tmp_path / "sdk.sqlite"
    storage = await prepared_sqlite_runtime(path)
    try:
        database = storage.database
        author = DraftAuthor("https://issuer.example", "admin")
        submission = await _new_submission(database, author, "probe", targets=(_ISSUE_TRACKER,))
        managed = await DatabaseManagedConnectorStore(database).submit(submission)
        assert isinstance(managed, ManagedConnectorReceipt)
        store = DatabaseSdkHttpAuthenticationStore(database, AuthenticatedTextCipher("shared-configuration-secret"), bearer_encryption_available=True)
        key = SdkHttpAuthenticationKey(managed.connector_id, submission.revision.revision_id, _ISSUE_TRACKER.target_id)
        token = "test-token-must-not-be-in-sqlite"
        selection = BearerSdkHttp(
            origin="https://tracker.example", authentication_type="bearer", bearer_token=SecretStr(token),
        )
        await put_binding(database, store, key, selection)
        saved = (await store.read(managed.connector_id)).configured[_ISSUE_TRACKER.target_id]
    finally:
        await storage.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        store = DatabaseSdkHttpAuthenticationStore(reopened.database, AuthenticatedTextCipher("shared-configuration-secret"), bearer_encryption_available=True)
        snapshot = await store.read(managed.connector_id)
        assert snapshot.active_revision_id == submission.revision.revision_id
        assert snapshot.configured == {_ISSUE_TRACKER.target_id: saved}
        assert snapshot.ready
        assert saved.authentication.origin == selection.origin
        assert saved.authentication.authentication_type == "bearer"
        assert (await store.bearer_token_for(key, saved.version)).get_secret_value() == token
        assert token.encode() not in path.read_bytes()
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_http_target_reader_only_returns_declarations_of_effective_pin(tmp_path: Path) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "sdk.sqlite")
    try:
        database = runtime.database
        author = DraftAuthor("https://issuer.example", "admin")
        submission = await _new_submission(database, author, "probe", targets=(_ISSUE_TRACKER,))
        managed = await DatabaseManagedConnectorStore(database).submit(submission)
        assert isinstance(managed, ManagedConnectorReceipt)
        original = submission.revision
        drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
        next_pin = await drafts.save_revision(AdministratorDraftAuthor(author), original.draft_id, original.revision_id, "offline probe")
        assert isinstance(next_pin, DraftReceipt)
        reader = DatabasePinnedSdkSourceReader(database)
        assert await reader.read_pinned_targets(managed.connector_id) == PinnedTargets(
            EffectiveSdkPin(original, submission.profile_id), http_inventory(_ISSUE_TRACKER),
        )
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            assert await session.insert(MANAGED_ACTIVE_REVISION_TABLE, InsertCommand(row=ManagedActiveRevision(
                connector_id=str(managed.connector_id), revision_id=str(next_pin.revision_id),
                source_sha256=next_pin.source_sha256, profile_id="next-profile",
            )))
            key = ManagedInventoryKey(connector_id=str(managed.connector_id))
            row = inventory_row(key.connector_id, replace(submission.snapshot, targets=http_inventory()), EffectiveSdkPin(next_pin, "next-profile"))
            await session.upsert(MANAGED_INVENTORY_TABLE, UpsertCommand(key=key, row=row))

        assert await reader.read_pinned_targets(managed.connector_id) == PinnedTargets(
            EffectiveSdkPin(next_pin, "next-profile"), http_inventory(),
        )
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_managed_deletion_preserves_draft_revisions_and_releases_the_submission(tmp_path: Path) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "sdk.sqlite")
    try:
        database = runtime.database
        author = DraftAuthor("https://issuer.example", "admin")
        draft_author = AdministratorDraftAuthor(author)
        submission = await _new_submission(database, author, "probe", targets=(_ISSUE_TRACKER,))
        original = submission.revision
        drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
        revised = await drafts.save_revision(draft_author, original.draft_id, original.revision_id, "revised probe")
        assert isinstance(revised, DraftReceipt)
        store = DatabaseManagedConnectorStore(database)
        managed = await store.submit(submission)
        assert isinstance(managed, ManagedConnectorReceipt)

        overrides = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
        key = ConnectorCapabilityDescriptionKey(kind="sdk", connector_id=sdk_permission_id(managed.connector_id))
        await overrides.set(SetCapabilityDescriptionOverride(key=key, description="Custom description", expected_revision=0))
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            deleted = await DatabaseManagedConnectorDeletion.delete_in_session(session, managed.connector_id)
        assert (await overrides.get(key)).revision == 0

        assert deleted is ManagedConnectorDeletionResult.DELETED
        assert await store.find_submission(original) is ManagedSubmissionMissing.NOT_SUBMITTED
        assert await _read_submission_actor(database, original) is None
        async with database.read_session() as session:
            assert not await session.find_many(MANAGED_HTTP_TARGET_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        original_source = await drafts.read_revision(draft_author, original.draft_id, original.revision_id)
        revised_source = await drafts.read_revision(draft_author, revised.draft_id, revised.revision_id)
        assert original_source.source == "probe"
        assert revised_source.source == "revised probe"
        events = await DatabaseEventStream(database).list_after(0, 10)
        _, cleared, deleted = events
        assert cleared.event.event_type == "connector.capability_description_override.changed"
        assert cleared.event.metadata["action"] == "clear"
        assert deleted.event.event_type == "connector.discovery.changed"
        assert deleted.event.metadata == {
            "connector_kind": "sdk", "connector_id": sdk_permission_id(managed.connector_id),
        }
        replacement = await store.submit(replace(submission, revision=revised))
        assert isinstance(replacement, ManagedConnectorReceipt)
        assert replacement.connector_id != managed.connector_id
        assert replacement.revision_id == revised.revision_id
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_managed_deletion_rolls_back_if_the_final_row_was_not_deleted(tmp_path: Path) -> None:
    path = tmp_path / "sdk.sqlite"
    runtime = await prepared_sqlite_runtime(path)
    try:
        database = runtime.database
        store = DatabaseManagedConnectorStore(database)
        submission = await _new_submission(
            database, DraftAuthor("https://issuer.example", "admin"), "probe", targets=(_ISSUE_TRACKER,),
        )
        managed = await store.submit(submission)
        assert isinstance(managed, ManagedConnectorReceipt)
        actor = await _read_submission_actor(database, submission.revision)
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER ignore_managed_delete BEFORE DELETE ON sdk_managed_connectors "
                "BEGIN SELECT RAISE(IGNORE); END"
            )

        with pytest.raises(ManagedConnectorDeletionUnconfirmed):
            async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                await DatabaseManagedConnectorDeletion.delete_in_session(session, managed.connector_id)

        assert await store.find_submission(submission.revision) == managed
        assert await _read_submission_actor(database, submission.revision) == actor
        targets = await DatabasePinnedSdkSourceReader(database).read_pinned_targets(managed.connector_id)
        assert targets.targets.for_kind(HTTP_INVENTORY).declarations == (_ISSUE_TRACKER,)
        assert not await DatabaseEventStream(database).list_after(0, 10)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_writes_admitted_before_deletion_cannot_recreate_connector_state(tmp_path: Path) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "sdk.sqlite")
    try:
        database = runtime.database
        submission = await _new_submission(database, DraftAuthor("https://issuer.example", "admin"), "probe")
        managed = await DatabaseManagedConnectorStore(database).submit(submission)
        assert isinstance(managed, ManagedConnectorReceipt)
        connector_id = sdk_permission_id(managed.connector_id)
        grants = await create_group_permission_store(database)
        group = await register_group_instance(database, "group")
        capability = ConnectorCapabilityRef(connector_id, "tool", "probe")
        patch = ConnectorPermissionPatch((), (CapabilityPermissionUpdate(capability, "enabled"),))
        targets = await grants.grant_targets(patch)
        overrides = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
        settings = CapabilityMutation(database, overrides, ExposureDefaults())
        catalog = DatabaseManagedConnectorCatalogStore(database)
        inventory = await catalog.read_inventory(managed.connector_id)
        assert isinstance(inventory, ManagedInventoryAvailable)
        reviewed = ManagedCapabilityChange(inventory, await catalog.read_configuration(managed.connector_id))

        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await DatabaseManagedConnectorDeletion.delete_in_session(session, managed.connector_id)

        whole = ConnectorPermissionPatch((ConnectorPermissionUpdate(connector_id, "enabled"),), ())
        assert await grants.write_existing_group_permissions(
            group, whole, await grants.grant_targets(whole),
        ) == ConnectorPermissionPatchFailure.UNSUPPORTED_RESOURCE_KIND
        assert await grants.write_existing_group_permissions(
            group, patch, targets,
        ) == ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
        with pytest.raises(ManagedConnectorNotFound):
            await grants.write_existing_group_permissions(group, patch, await grants.grant_targets(patch))
        result = await settings.apply_and_read(
            ConnectorCapabilityDescriptionKey(kind="sdk", connector_id=connector_id),
            (SetCapabilityActivation(
                operation="set_capability_activation", capability_kind="tool",
                capability_key="probe", activation_status="enabled",
            ),),
            policy_revisions("sdk", connector_id), reviewed, publish_tool_events=True,
        )
        assert isinstance(result, ConfigurationRejected)
        assert result.error.code == "capability_not_found"
        with pytest.raises(CapabilityDescriptionTargetNotFoundError):
            await overrides.set(SetCapabilityDescriptionOverride(
                key=ConnectorCapabilityDescriptionKey(kind="sdk", connector_id=connector_id),
                description="A stale override", expected_revision=0,
            ))
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_catalog_write_failure_rolls_back_managed_pin_and_submission_actor(tmp_path: Path) -> None:
    path = tmp_path / "sdk.sqlite"
    runtime = await prepared_sqlite_runtime(path)
    try:
        store = DatabaseManagedConnectorStore(runtime.database)
        submission = await _new_submission(runtime.database, DraftAuthor("https://issuer.example", "admin"), "probe")
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER reject_tool_catalog BEFORE INSERT ON sdk_managed_tool_catalogs "
                "BEGIN SELECT RAISE(ABORT, 'catalog rejected'); END"
            )

        with pytest.raises(ManagedSubmissionWriteUnconfirmed):
            await store.submit(submission)

        assert await store.find_submission(submission.revision) is ManagedSubmissionMissing.NOT_SUBMITTED
        assert await _read_submission_actor(runtime.database, submission.revision) is None
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_http_target_write_failure_rolls_back_submission_and_all_declarations(tmp_path: Path) -> None:
    path = tmp_path / "sdk.sqlite"
    runtime = await prepared_sqlite_runtime(path)
    try:
        database = runtime.database
        store = DatabaseManagedConnectorStore(database)
        submission = await _new_submission(
            database, DraftAuthor("https://issuer.example", "admin"), "probe", targets=(_ISSUE_TRACKER, _PROJECT_DIRECTORY),
        )
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER reject_projects_target BEFORE INSERT ON sdk_managed_http_targets "
                "WHEN NEW.target_id = 'projects' BEGIN SELECT RAISE(ABORT, 'target rejected'); END"
            )

        with pytest.raises(ManagedSubmissionWriteUnconfirmed):
            await store.submit(submission)

        assert await store.find_submission(submission.revision) is ManagedSubmissionMissing.NOT_SUBMITTED
        assert await _read_submission_actor(database, submission.revision) is None
        async with database.read_session() as session:
            assert not await session.find_many(MANAGED_HTTP_TARGET_TABLE, Query(NoFilter(), AllFields(), Unordered()))
    finally:
        await runtime.shutdown()
