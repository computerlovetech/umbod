from collections.abc import Awaitable, Callable
from re import fullmatch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr

from tests.support.sdk_configuration import begin_saved_check, configuration_targets, put_binding, save_settings
from tests.support.sdk_revision_application import AUTHOR, BASELINE_SOURCE, CANDIDATE_SOURCE, RevisionTestRuntime
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.drafts import DatabaseDraftStore, DraftReceipt, DraftRevision, SdkConnectorDrafts
from umbod.core.connectors.sdk.installed.models import InstalledBatch, InstalledDelivery, InstalledKey, ReconcileResult
from umbod.core.connectors.sdk.installed.store import DatabaseInstalledStore
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.configuration_evidence import read_configuration_evidence
from umbod.core.connectors.sdk.managed.configuration_schema import inactive_connector_snapshot
from umbod.core.connectors.sdk.managed.http_authentication import BearerSdkHttp, SdkHttpAuthenticationKey
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore, remove_http_in_session
from umbod.core.connectors.sdk.managed.http_binding_store import HTTP_BINDINGS
from umbod.core.connectors.sdk.managed.models import ManagedConnectorReceipt, SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.schema import (
    CONFIGURATION_GENERATION_CONNECTOR, CONFIGURATION_GENERATIONS,
    MANAGED_CONNECTOR_TABLE, MANAGED_INVENTORY_TABLE, ManagedTargetKey, ManagedInventoryKey,
)
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.source import source_digest
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import AllFields, Database, DeleteQuery, Equals, InsertCommand, NoFilter, Query, TransactionMode, Unordered, UpsertCommand
from umbod.core.publishing.factories import create_connector_publishing_store

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def submitted(catalog_database: Database) -> ManagedConnectorReceipt:
    revision = await SdkConnectorDrafts(DatabaseDraftStore(catalog_database)).create(AUTHOR, BASELINE_SOURCE)
    runtime = RevisionTestRuntime()
    manifest = runtime.manifests[BASELINE_SOURCE].model_copy(update={"http_targets": {"first": "Read issues", "second": "Read tasks"}})
    submission = SdkConnectorSubmission(revision, runtime.profile_id, inactive_connector_snapshot(manifest), AUTHOR.author)
    receipt = await DatabaseManagedConnectorStore(catalog_database).submit(submission)
    assert isinstance(receipt, ManagedConnectorReceipt)
    return receipt


async def test_publication_aba_changes_the_shared_token_without_changing_the_active_revision(
    catalog_database: Database, submitted: ManagedConnectorReceipt,
) -> None:
    store = DatabaseManagedConnectorCatalogStore(catalog_database)
    publishing = await create_connector_publishing_store(catalog_database)
    connector_id = submitted.connector_id
    permission_id = sdk_permission_id(connector_id)
    targets = configuration_targets(catalog_database)
    initial = await store.read_configuration(connector_id)
    await publishing.publish_connector(permission_id)
    before = await store.read_with_targets(connector_id, targets)
    async with catalog_database.read_session() as session:
        evidence = await read_configuration_evidence(session, connector_id)
    assert evidence.published and before.published
    assert before.settings == evidence.current == await store.read_configuration(connector_id)
    assert fullmatch("[0-9a-f]{64}", evidence.current.revision)
    await publishing.unpublish_connector(permission_id)
    withdrawn = await store.read_with_targets(connector_id, targets)
    assert not withdrawn.published
    await publishing.publish_connector(permission_id)
    after = await store.read_with_targets(connector_id, targets)
    assert after.published and after.settings.active_revision_id == initial.active_revision_id
    assert len({initial.revision, before.settings.revision, withdrawn.settings.revision, after.settings.revision}) == 4


async def test_readiness_generation_and_verdict_each_invalidate_the_token(
    catalog_database: Database, submitted: ManagedConnectorReceipt,
) -> None:
    connector_id = submitted.connector_id
    store = DatabaseManagedConnectorCatalogStore(catalog_database)
    await save_settings(catalog_database, connector_id, {"workspace": "private"})
    before = await store.read_configuration(connector_id)
    check = await begin_saved_check(catalog_database, connector_id)
    checking = await store.read_configuration(connector_id)
    readiness = DatabaseManagedSdkReadinessStore(catalog_database)
    await readiness.record_rejected(connector_id, check.generation)
    rejected = await store.read_configuration(connector_id)
    assert await readiness.record_ready(connector_id, check.generation)
    ready = await store.read_configuration(connector_id)
    assert before.generation == checking.generation == rejected.generation == ready.generation
    assert len({before.revision, checking.revision, rejected.revision, ready.revision}) == 4
    assert "private" not in repr(ready)


async def test_unedited_binding_ciphertext_and_deletion_marker_are_bound_without_a_cipher(
    catalog_database: Database, submitted: ManagedConnectorReceipt,
) -> None:
    connector_id = submitted.connector_id
    catalog = DatabaseManagedConnectorCatalogStore(catalog_database)
    initial = await catalog.read_configuration(connector_id)
    http = DatabaseSdkHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher("test-key"), bearer_encryption_available=True)
    key = SdkHttpAuthenticationKey(connector_id, submitted.revision_id, "second")
    auth = BearerSdkHttp(origin="https://tasks.example", authentication_type="bearer", bearer_token=SecretStr("private-token"))
    await put_binding(catalog_database, http, key, auth)
    bound = await catalog.read_configuration(connector_id)
    other_cipher = await catalog.read_with_targets(connector_id, configuration_targets(catalog_database))
    assert other_cipher.settings.revision == bound.revision
    target = ManagedTargetKey.for_revision(connector_id, submitted.revision_id, "second")
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        row = await HTTP_BINDINGS.credentials.find(session, target)
        assert row is not None
        damaged = row.model_copy(update={"encrypted_bearer_token": "damaged"})
        await session.upsert(HTTP_BINDINGS.credentials.table, UpsertCommand(key=target, row=damaged))
    corrupted = await catalog.read_configuration(connector_id)
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await remove_http_in_session(session, target)
    removed = await catalog.read_configuration(connector_id)
    assert initial.generation == removed.generation
    assert len({initial.revision, bound.revision, corrupted.revision, removed.revision}) == 4


@pytest.mark.parametrize("damage", ["missing", "mismatch"])
async def test_stored_binding_requires_its_version_marker(
    catalog_database: Database, submitted: ManagedConnectorReceipt, damage: str,
) -> None:
    connector = submitted.connector_id
    http = DatabaseSdkHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher("test-key"), bearer_encryption_available=True)
    key = SdkHttpAuthenticationKey(connector, submitted.revision_id, "first")
    auth = BearerSdkHttp(origin="https://tasks.example", authentication_type="bearer", bearer_token=SecretStr("private-token"))
    await put_binding(catalog_database, http, key, auth)
    target = ManagedTargetKey.for_revision(connector, submitted.revision_id, "first")
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        markers = HTTP_BINDINGS.generations
        if damage == "missing":
            await markers.clear(session, str(connector))
        else:
            marker = await markers.find(session, target)
            assert marker is not None
            changed = marker.model_copy(update={"generation": str(uuid4())})
            await session.upsert(markers.table, UpsertCommand(key=target, row=changed))
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(connector)


async def test_saved_settings_cannot_be_reviewed_as_an_initial_generation(
    catalog_database: Database, submitted: ManagedConnectorReceipt,
) -> None:
    await save_settings(catalog_database, submitted.connector_id, {"workspace": "private"})
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(CONFIGURATION_GENERATIONS, DeleteQuery(Equals(CONFIGURATION_GENERATION_CONNECTOR, str(submitted.connector_id))))
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(submitted.connector_id)


async def test_target_evidence_for_an_undeclared_target_cannot_receive_a_configuration_token(
    catalog_database: Database, submitted: ManagedConnectorReceipt,
) -> None:
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        catalog = await session.find_one(MANAGED_INVENTORY_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        assert catalog is not None and isinstance(catalog.tool_keys, dict)
        damaged = dict(catalog.tool_keys, http_requirements={"unknown": {"authentication": "bearer"}})
        key = ManagedInventoryKey(connector_id=catalog.connector_id)
        await session.upsert(MANAGED_INVENTORY_TABLE, UpsertCommand(key=key, row=catalog.model_copy(update={"tool_keys": damaged})))
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(submitted.connector_id)


async def test_source_corruption_prevents_reading_a_configuration_token(
    catalog_database: Database, submitted: ManagedConnectorReceipt,
    replace_source_bytes: Callable[[Database, DraftReceipt, str], Awaitable[None]],
) -> None:
    async with catalog_database.read_session() as session:
        evidence = await read_configuration_evidence(session, submitted.connector_id)
    await replace_source_bytes(catalog_database, evidence.scope.pin.revision, "private replacement")
    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(submitted.connector_id)
    assert not str(failure.value)


async def test_ambiguous_managed_ownership_cannot_receive_a_configuration_token(
    catalog_database: Database, submitted: ManagedConnectorReceipt,
) -> None:
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        row = await session.find_one(MANAGED_CONNECTOR_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        assert row is not None
        other = row.model_copy(update={"draft_id": str(uuid4())})
        await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=other))
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(submitted.connector_id)


def _delivery(draft_id: UUID, source: str) -> InstalledDelivery:
    runtime = RevisionTestRuntime()
    revision = DraftRevision(DraftReceipt(draft_id, uuid4(), source_digest(source).hex()), source)
    return InstalledDelivery(InstalledKey("example", "greeting"), revision, runtime.profile_id, runtime.manifests[source])


async def test_installed_candidate_does_not_replace_the_active_pin_and_withdrawal_invalidates_evidence(
    catalog_database: Database,
) -> None:
    installations = DatabaseInstalledStore(catalog_database)
    draft_id = uuid4()
    initial = _delivery(draft_id, BASELINE_SOURCE)
    candidate = _delivery(draft_id, CANDIDATE_SOURCE)
    assert await installations.reconcile(InstalledBatch(1, "a", "b", (initial,))) is ReconcileResult.APPLIED
    catalog = DatabaseManagedConnectorCatalogStore(catalog_database)
    connector, = await catalog.list_connectors()
    before = await catalog.read_configuration(connector.connector_id)
    assert await installations.reconcile(InstalledBatch(2, "a", "c", (candidate,))) is ReconcileResult.APPLIED
    pending = await catalog.read_configuration(connector.connector_id)
    assert pending.active_revision_id == before.active_revision_id and pending.fields == before.fields
    assert await installations.reconcile(InstalledBatch(3, "d", "e", ())) is ReconcileResult.APPLIED
    with pytest.raises(ManagedConnectorNotFound):
        await catalog.read_configuration(connector.connector_id)
    assert await installations.reconcile(InstalledBatch(4, "a", "b", (initial,))) is ReconcileResult.APPLIED
    restored = await catalog.read_configuration(connector.connector_id)
    assert restored.active_revision_id == before.active_revision_id
    assert restored.revision != before.revision
