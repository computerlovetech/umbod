import sqlite3
from asyncio import gather
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.sdk_revision_application import BASELINE_SOURCE, CANDIDATE_SOURCE, RevisionTestRuntime
from umbod.core.connectors.sdk.draft_validation import ValidationOutcome
from umbod.core.connectors.sdk.drafts import DraftReadUnavailable, DraftReceipt
from umbod.core.connectors.sdk.installed.models import InstalledOrigin, InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.queries import read_installed_revision
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.persistence import Database

pytestmark = pytest.mark.asyncio

_PACKAGE = InstalledPackage("example-tools", "/data/example_tools-1.dist-info", ("greeter",))


@dataclass(frozen=True)
class _Reader:
    source: str

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {"greeter": self.source}


async def _reconcile(database: Database, generation: int, source: str) -> ReconcileResult:
    return await reconcile_installed(database, InstalledSelection(generation, (_PACKAGE,)), RevisionTestRuntime(), _Reader(source))


async def _origin(database: Database) -> InstalledOrigin:
    item, = await DatabaseManagedConnectorCatalogStore(database).list_connectors()
    assert isinstance(item.origin, InstalledOrigin)
    return item.origin


async def test_workers_share_one_baseline_and_one_candidate_across_restart(tmp_path: Path) -> None:
    path = tmp_path / "rollout.sqlite"
    first = await prepared_sqlite_runtime(path)
    second = await prepared_sqlite_runtime(path)
    try:
        for generation, source in ((1, BASELINE_SOURCE), (2, CANDIDATE_SOURCE)):
            results = await gather(
                _reconcile(first.database, generation, source),
                _reconcile(second.database, generation, source),
            )
            assert set(results) == {ReconcileResult.APPLIED, ReconcileResult.UNCHANGED}
        pending = await _origin(first.database)
        assert pending.status == "pending" and isinstance(pending.candidate, DraftReceipt)
    finally:
        await first.shutdown()
        await second.shutdown()

    restarted = await prepared_sqlite_runtime(path)
    try:
        assert await _reconcile(restarted.database, 2, BASELINE_SOURCE) is ReconcileResult.CONFLICT
        assert await _reconcile(restarted.database, 1, BASELINE_SOURCE) is ReconcileResult.STALE
        assert await _reconcile(restarted.database, 2, CANDIDATE_SOURCE) is ReconcileResult.UNCHANGED
        assert await _origin(restarted.database) == pending
        with closing(sqlite3.connect(path)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM sdk_connector_revisions").fetchone() == (2,)
            assert connection.execute("SELECT COUNT(*) FROM sdk_connector_shared_drafts").fetchone() == (0,)
            assert connection.execute("SELECT COUNT(*) FROM sdk_connector_revision_validations").fetchone() == (2,)
    finally:
        await restarted.shutdown()


async def test_divergent_workers_cannot_merge_one_generation(tmp_path: Path) -> None:
    path = tmp_path / "conflict.sqlite"
    first = await prepared_sqlite_runtime(path)
    second = await prepared_sqlite_runtime(path)
    try:
        outcomes = await gather(
            _reconcile(first.database, 10, BASELINE_SOURCE),
            _reconcile(second.database, 10, CANDIDATE_SOURCE),
        )
        assert set(outcomes) == {ReconcileResult.APPLIED, ReconcileResult.CONFLICT}
        winner = (BASELINE_SOURCE, CANDIDATE_SOURCE)[outcomes.index(ReconcileResult.APPLIED)]
        origin = await _origin(second.database)
        assert origin.status == "current"
        pin = await DatabasePinnedSdkSourceReader(first.database).read_pinned_bundle(origin.connector_id)
        assert pin.source.source == winner
    finally:
        await first.shutdown()
        await second.shutdown()


class _InterleavingValidator(RevisionTestRuntime):
    def __init__(self, other: Database, generation: int) -> None:
        super().__init__()
        self.other = other
        self.generation = generation
        self.calls = 0

    async def validate(self, source: str) -> ValidationOutcome:
        self.calls += 1
        if self.calls == 1:
            assert await _reconcile(self.other, self.generation, BASELINE_SOURCE) is ReconcileResult.APPLIED
        return await super().validate(source)


@pytest.mark.parametrize("concurrent_generation", [1, 3])
async def test_concurrent_first_submission_rechecks_proposed_uuid_before_write(tmp_path: Path, concurrent_generation: int) -> None:
    path = tmp_path / "interleaved.sqlite"
    first = await prepared_sqlite_runtime(path)
    second = await prepared_sqlite_runtime(path)
    try:
        validator = _InterleavingValidator(second.database, concurrent_generation)
        result = await reconcile_installed(first.database, InstalledSelection(2, (_PACKAGE,)), validator, _Reader(CANDIDATE_SOURCE))
        origin = await _origin(first.database)
        if concurrent_generation == 3:
            assert result is ReconcileResult.STALE and origin.generation == 3
            assert origin.status == "current" and validator.calls == 1
        else:
            assert result is ReconcileResult.APPLIED and origin.generation == 2
            assert isinstance(origin.candidate, DraftReceipt) and origin.candidate.draft_id == origin.draft_id
            assert validator.calls == 2
        pin = await DatabasePinnedSdkSourceReader(second.database).read_pinned_bundle(origin.connector_id)
        assert pin.source.source == BASELINE_SOURCE
    finally:
        await first.shutdown()
        await second.shutdown()


async def test_failed_fence_write_rolls_back_omission_candidate_and_events(tmp_path: Path) -> None:
    path = tmp_path / "rollback.sqlite"
    runtime = await prepared_sqlite_runtime(path)
    database = runtime.database
    try:
        assert await _reconcile(database, 1, BASELINE_SOURCE) is ReconcileResult.APPLIED
        assert await _reconcile(database, 2, CANDIDATE_SOURCE) is ReconcileResult.APPLIED
        pending = await _origin(database)
        with closing(sqlite3.connect(path)) as connection, connection:
            count = connection.execute("SELECT COUNT(*) FROM messaging_events").fetchone()
            connection.execute(
                "CREATE TRIGGER reject_fence BEFORE UPDATE ON sdk_installed_fence "
                "BEGIN SELECT RAISE(ABORT, 'fence write failure'); END"
            )
        omitted = InstalledSelection(3, ())
        assert await reconcile_installed(database, omitted, RevisionTestRuntime(), _Reader("")) is ReconcileResult.UNAVAILABLE
        assert await _origin(database) == pending
        with closing(sqlite3.connect(path)) as connection, connection:
            assert connection.execute("SELECT COUNT(*) FROM messaging_events").fetchone() == count
            connection.execute("DROP TRIGGER reject_fence")
        assert await reconcile_installed(database, omitted, RevisionTestRuntime(), _Reader("")) is ReconcileResult.APPLIED
        assert not await DatabaseManagedConnectorCatalogStore(database).list_connectors()
    finally:
        await runtime.shutdown()


async def test_tampered_candidate_never_passes_exact_read(tmp_path: Path) -> None:
    path = tmp_path / "tampered.sqlite"
    runtime = await prepared_sqlite_runtime(path)
    try:
        assert await _reconcile(runtime.database, 1, BASELINE_SOURCE) is ReconcileResult.APPLIED
        assert await _reconcile(runtime.database, 2, CANDIDATE_SOURCE) is ReconcileResult.APPLIED
        pending = await _origin(runtime.database)
        assert isinstance(pending.candidate, DraftReceipt)
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "UPDATE sdk_connector_revisions SET source = 'changed' WHERE revision_id = ?",
                (str(pending.candidate.revision_id),),
            )
        async with runtime.database.read_session() as session:
            with pytest.raises(DraftReadUnavailable):
                await read_installed_revision(session, pending.draft_id, pending.candidate.revision_id)
    finally:
        await runtime.shutdown()
