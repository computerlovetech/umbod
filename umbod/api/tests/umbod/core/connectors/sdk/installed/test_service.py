from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from uuid import uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.sdk_revision_application import AUTHOR, BASELINE_SOURCE, CANDIDATE_SOURCE, EDITOR, RevisionTestRuntime
from umbod.core.connectors.sdk.draft_validation import SdkDraftValidation, ValidationChecks, ValidationOutcome
from umbod.core.connectors.sdk.drafts import (
    DatabaseDraftStore, DraftReadUnavailable, DraftReceipt, DraftRevisionNotFound, SdkConnectorDrafts,
)
from umbod.core.connectors.sdk.drafts.schema import SHARED_DRAFT_TABLE, DraftKey
from umbod.core.connectors.sdk.installed.models import (
    InstalledKey, InstalledOrigin, InstalledOriginUnavailable, InstalledPackage, InstalledSelection, McpOrigin, NoCandidate,
    ReconcileResult,
)
from umbod.core.connectors.sdk.installed.queries import (
    connector_origin, installed_origin, managed_draft_ids, read_installed_revision,
)
from umbod.core.connectors.sdk.installed.schema import INSTALLATIONS, InstallationRow
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.installed.store import consume_candidate
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.deletion_store import DatabaseManagedConnectorDeletion
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorDeletionUnconfirmed
from umbod.core.connectors.sdk.managed.service import SdkConnectorSubmit
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.source import ConnectorSource, InvalidConnectorSource, as_bundle, make_source
from umbod.core.persistence import Database, InsertCommand, TransactionMode

pytestmark = pytest.mark.asyncio

_PACKAGE = InstalledPackage("example-tools", "/private/example_tools-1.dist-info", ("greeter",))


@dataclass(frozen=True)
class _Reader:
    contents: dict[str, ConnectorSource]

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        if package.name == "missing":
            raise InvalidConnectorSource(package.dist_info)
        return self.contents


class _Validator(RevisionTestRuntime):
    async def validate(self, source: ConnectorSource) -> ValidationOutcome:
        return await super().validate(as_bundle(source).entry)


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


async def _deliver(database: Database, generation: int, source: ConnectorSource) -> InstalledOrigin:
    selection = InstalledSelection(generation, (_PACKAGE,))
    result = await reconcile_installed(database, selection, _Validator(), _Reader({"greeter": source}))
    assert result is ReconcileResult.APPLIED
    summary, = await DatabaseManagedConnectorCatalogStore(database).list_connectors()
    assert isinstance(summary.origin, InstalledOrigin)
    return summary.origin


async def test_identical_distributions_and_shared_draft_have_independent_ownership(database: Database) -> None:
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    shared = await drafts.create(AUTHOR, BASELINE_SOURCE)
    other = InstalledPackage("other", "/other.dist-info", _PACKAGE.directories)
    selection = InstalledSelection(1, (_PACKAGE, other))
    reader = _Reader({"greeter": BASELINE_SOURCE})
    assert await reconcile_installed(database, selection, _Validator(), reader) is ReconcileResult.APPLIED
    assert await reconcile_installed(database, replace(selection, packages=(other, _PACKAGE)), _Validator(), reader) is ReconcileResult.UNCHANGED
    catalog = DatabaseManagedConnectorCatalogStore(database)
    first, second = await catalog.list_connectors()
    assert isinstance(first.origin, InstalledOrigin) and isinstance(second.origin, InstalledOrigin)
    assert first.connector_id != second.connector_id
    assert len({first.origin.draft_id, second.origin.draft_id, shared.draft_id}) == 3
    assert not first.configured and not second.configured
    async with database.read_session() as session:
        assert await installed_origin(session, shared.draft_id) is McpOrigin.MCP
        assert await connector_origin(session, first.connector_id) == first.origin
        with pytest.raises(InstalledOriginUnavailable):
            await connector_origin(session, uuid4())
    page = await drafts.list_drafts(EDITOR, 10, None)
    assert [item.draft_id for item in page.drafts] == [shared.draft_id]
    assert (await drafts.read_revision(EDITOR, shared.draft_id, shared.revision_id)).receipt == shared


async def test_installed_lineage_refuses_editor_operations_and_deletion_even_with_stray_marker(database: Database) -> None:
    origin = await _deliver(database, 1, BASELINE_SOURCE)
    active = await DatabaseManagedConnectorCatalogStore(database).read_active_revision_id(origin.connector_id)
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    validation = SdkDraftValidation(drafts, _Validator(), 1)
    submit = SdkConnectorSubmit(drafts, lambda: validation, DatabaseManagedConnectorStore(database))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(SHARED_DRAFT_TABLE, InsertCommand(row=DraftKey(draft_id=str(origin.draft_id))))
    with pytest.raises(DraftRevisionNotFound):
        await drafts.read_revision(EDITOR, origin.draft_id, active)
    with pytest.raises(DraftRevisionNotFound):
        await drafts.save_revision(EDITOR, origin.draft_id, active, CANDIDATE_SOURCE)
    with pytest.raises(DraftRevisionNotFound):
        await validation.validate_revision(EDITOR, origin.draft_id, active)
    with pytest.raises(DraftRevisionNotFound):
        await submit.submit(EDITOR, origin.draft_id, active)
    with pytest.raises(DraftReadUnavailable):
        await drafts.list_drafts(EDITOR, 10, None)
    async with database.read_session() as session:
        assert not await managed_draft_ids(session, (str(origin.draft_id),))
        with pytest.raises(InstalledOriginUnavailable):
            await installed_origin(session, origin.draft_id)
    with pytest.raises(ManagedConnectorDeletionUnconfirmed):
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await DatabaseManagedConnectorDeletion.delete_in_session(session, origin.connector_id)


async def test_conflicting_installation_for_same_managed_id_blocks_access(database: Database) -> None:
    origin = await _deliver(database, 1, BASELINE_SOURCE)
    alias = InstallationRow(
        name="other", directory="greeter", draft_id=str(uuid4()), connector_id=str(origin.connector_id),
        generation=1, selected=True, status="current", candidate_id="", candidate_sha256="",
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(INSTALLATIONS, InsertCommand(row=alias))
    async with database.read_session() as session:
        with pytest.raises(InstalledOriginUnavailable):
            await connector_origin(session, origin.connector_id)
        assert not await managed_draft_ids(session, (str(origin.draft_id),))
    assert await DatabaseManagedConnectorCatalogStore(database).list_connectors() == ()


async def test_first_failure_is_fenced_and_logs_only_safe_key_and_reason(database: Database, caplog: pytest.LogCaptureFixture) -> None:
    missing = replace(_PACKAGE, name="missing")
    selection = InstalledSelection(7, (missing,))
    assert await reconcile_installed(database, selection, _Validator(), _Reader({})) is ReconcileResult.APPLIED
    assert "missing/greeter" in caplog.text and "/private/" not in caplog.text
    assert await DatabaseManagedConnectorCatalogStore(database).list_connectors() == ()
    same_generation = InstalledSelection(7, (_PACKAGE,))
    reader = _Reader({"greeter": BASELINE_SOURCE})
    assert await reconcile_installed(database, same_generation, _Validator(), reader) is ReconcileResult.CONFLICT
    assert await reconcile_installed(database, InstalledSelection(6, ()), _Validator(), reader) is ReconcileResult.STALE
    assert (await _deliver(database, 8, BASELINE_SOURCE)).status == "current"


@pytest.mark.parametrize(("identifier", "version"), [("greeting", 2), ("Greeting", 2), ("greeting", 3)])
async def test_duplicate_declared_ids_rejected_within_package_only(database: Database, identifier: str, version: int) -> None:
    validator = _Validator()
    validator.manifests[CANDIDATE_SOURCE] = validator.manifests[CANDIDATE_SOURCE].model_copy(
        update={"connector_id": identifier, "manifest_version": version},
    )
    duplicates = replace(_PACKAGE, directories=("left", "right"))
    valid = InstalledPackage("other", "/other.dist-info", ("greeter", "missing"))
    selection = InstalledSelection(1, (duplicates, valid))
    reader = _Reader({"left": BASELINE_SOURCE, "right": CANDIDATE_SOURCE, "greeter": BASELINE_SOURCE})
    assert await reconcile_installed(database, selection, validator, reader) is ReconcileResult.APPLIED
    summary, = await DatabaseManagedConnectorCatalogStore(database).list_connectors()
    assert isinstance(summary.origin, InstalledOrigin)
    assert summary.origin.key == InstalledKey("other", "greeter")


@pytest.mark.parametrize("failure", ["invalid", "inconclusive", "undeclared_probe", "identity"])
async def test_invalid_replacement_clears_exact_candidate_and_retains_baseline(database: Database, failure: str) -> None:
    original = await _deliver(database, 1, BASELINE_SOURCE)
    pending = await _deliver(database, 2, CANDIDATE_SOURCE)
    candidate = pending.candidate
    assert isinstance(candidate, DraftReceipt)
    validator = _Validator()
    manifest = validator.manifests[CANDIDATE_SOURCE]
    if failure in ("invalid", "inconclusive"):
        checks = ValidationChecks("failed", "not_checked", "not_checked", "not_checked")
        validator.validation_overrides[CANDIDATE_SOURCE] = ValidationOutcome(failure, checks, (), False)
    elif failure == "undeclared_probe":
        validator.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update={"manifest_version": 3, "connection_test": "probe"})
    else:
        validator.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update={"connector_id": "different"})
    selection = InstalledSelection(3, (_PACKAGE,))
    reader = _Reader({"greeter": CANDIDATE_SOURCE})
    assert await reconcile_installed(database, selection, validator, reader) is ReconcileResult.APPLIED
    async with database.read_session() as session:
        assert await installed_origin(session, original.draft_id) == replace(original, generation=3, status="failed")
        with pytest.raises(DraftRevisionNotFound):
            await read_installed_revision(session, original.draft_id, candidate.revision_id)
    with pytest.raises(InstalledOriginUnavailable):
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await consume_candidate(session, candidate)
    replacement = await _deliver(database, 4, CANDIDATE_SOURCE)
    assert isinstance(replacement.candidate, DraftReceipt) and replacement.candidate.revision_id != candidate.revision_id
    assert (await DatabasePinnedSdkSourceReader(database).read_pinned_bundle(original.connector_id)).source.source == BASELINE_SOURCE


@pytest.mark.parametrize("change", ["profile", "manifest"])
async def test_same_generation_rejects_different_validation_evidence(database: Database, change: str) -> None:
    original = await _deliver(database, 1, BASELINE_SOURCE)
    validator = _Validator()
    manifest = validator.manifests[BASELINE_SOURCE]
    if change == "profile":
        validator.profile_id = "different-profile"
    else:
        validator.manifests[BASELINE_SOURCE] = manifest.model_copy(update={"description": "Different description"})
    selection = InstalledSelection(1, (_PACKAGE,))
    reader = _Reader({"greeter": BASELINE_SOURCE})
    assert await reconcile_installed(database, selection, validator, reader) is ReconcileResult.CONFLICT
    assert (await DatabaseManagedConnectorCatalogStore(database).read_summary(original.connector_id)).origin == original


@pytest.mark.parametrize("filename", ["helper.py", "greeting.txt"])
async def test_changed_supporting_file_appends_immutable_candidate_until_interruption(database: Database, filename: str) -> None:
    baseline = make_source(BASELINE_SOURCE, {filename: "before"})
    replacement = make_source(BASELINE_SOURCE, {filename: "after"})
    initial = await _deliver(database, 1, baseline)
    pending = await _deliver(database, 2, replacement)
    assert isinstance(pending.candidate, DraftReceipt) and pending.status == "pending"
    assert await _deliver(database, 3, replacement) == replace(pending, generation=3)
    async with database.read_session() as session:
        read = await read_installed_revision(session, initial.draft_id, pending.candidate.revision_id)
        assert read.source == replacement
    current = await _deliver(database, 4, baseline)
    assert current == replace(initial, generation=4)
    assert current.candidate is NoCandidate.NONE
    assert (await _deliver(database, 5, replacement)).candidate != pending.candidate


async def test_moving_distribution_needs_new_generation_but_keeps_identical_active_receipt(database: Database) -> None:
    initial = await _deliver(database, 1, BASELINE_SOURCE)
    catalog = DatabaseManagedConnectorCatalogStore(database)
    active = await catalog.read_active_revision_id(initial.connector_id)
    moved = replace(_PACKAGE, dist_info="/updated/example_tools-2.dist-info")
    reader = _Reader({"greeter": BASELINE_SOURCE})
    assert await reconcile_installed(database, InstalledSelection(1, (moved,)), _Validator(), reader) is ReconcileResult.CONFLICT
    assert await reconcile_installed(database, InstalledSelection(2, (moved,)), _Validator(), reader) is ReconcileResult.APPLIED
    summary, = await catalog.list_connectors()
    assert summary.origin == replace(initial, generation=2)
    assert await catalog.read_active_revision_id(initial.connector_id) == active


async def test_failed_reselection_does_not_restore_availability(database: Database) -> None:
    initial = await _deliver(database, 1, BASELINE_SOURCE)
    assert await reconcile_installed(database, InstalledSelection(2, ()), _Validator(), _Reader({})) is ReconcileResult.APPLIED
    assert await reconcile_installed(database, InstalledSelection(3, (_PACKAGE,)), _Validator(), _Reader({})) is ReconcileResult.APPLIED
    async with database.read_session() as session:
        assert await connector_origin(session, initial.connector_id) == replace(initial, selected=False, generation=3, status="failed")
    assert await _deliver(database, 4, BASELINE_SOURCE) == replace(initial, generation=4)
