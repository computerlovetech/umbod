import sqlite3
from asyncio import gather
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftHeadChanged,
    DraftMetadata,
    DraftPage,
    DraftReadUnavailable,
    DraftReceipt,
    DraftRevision,
    DraftRevisionNotFound,
    DraftValidationSummary,
    DraftWriteUnconfirmed,
    EndOfDraftPage,
    NoDraftValidation,
    SdkConnectorDrafts,
    require_draft_author,
)
from umbod.core.connectors.sdk.drafts import store as draft_store_module
from umbod.core.connectors.sdk.drafts.queries import DraftReadFailure
from umbod.core.connectors.sdk.drafts.schema import DraftRow
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader, PinnedSdkSourceUnavailable
from umbod.core.connectors.sdk.source import encode_source, make_source
from umbod.core.persistence import ReadSession

pytestmark = pytest.mark.asyncio

_AUTHOR = CallerContext(
    authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
    subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://accounts.example"), subject="author"),
)
_CREATOR = AdministratorDraftAuthor(require_draft_author(_AUTHOR, allow_local_development=False))
_EDITOR = AdministratorDraftAuthor(DraftAuthor("https://collaborators.example", "author"))


@asynccontextmanager
async def _drafts(database_path: Path) -> AsyncIterator[SdkConnectorDrafts]:
    runtime = await prepared_sqlite_runtime(database_path)
    try:
        yield SdkConnectorDrafts(DatabaseDraftStore(runtime.database))
    finally:
        await runtime.shutdown()


async def test_sqlite_restart_preserves_exact_draft_source_and_earlier_revisions(tmp_path: Path) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    original = "  invalid syntax ???\r\n# æ\r\n"
    async with _drafts(database_path) as drafts:
        first = await drafts.create(_CREATOR, original)
        second = await drafts.save_revision(_CREATOR, first.draft_id, first.revision_id, "new source")
        assert isinstance(second, DraftReceipt)

    async with _drafts(database_path) as drafts:
        first_revision = await drafts.read_revision(_CREATOR, first.draft_id, first.revision_id)
        second_revision = await drafts.read_revision(_CREATOR, second.draft_id, second.revision_id)
        assert (first_revision.receipt, first_revision.source) == (first, original)
        assert (second_revision.receipt, second_revision.source) == (second, "new source")
        stale = await drafts.save_revision(_CREATOR, first.draft_id, first.revision_id, "stale write")
        assert isinstance(stale, DraftHeadChanged)


async def test_sqlite_restart_distinguishes_bundle_from_its_literal_encoding(tmp_path: Path) -> None:
    path = tmp_path / "drafts.sqlite3"
    source = make_source("import local_data\r\n", {"local_data.py": "name = 'æ'\r\n", "notes.json": "opaque\n"})
    literal = encode_source(source)
    async with _drafts(path) as drafts:
        first = await drafts.create(_CREATOR, literal)
        second = await drafts.save_revision(_EDITOR, first.draft_id, first.revision_id, source)
        assert isinstance(second, DraftReceipt)
        assert first.source_sha256 != second.source_sha256

    async with _drafts(path) as drafts:
        head = await drafts.read_draft(_CREATOR, first.draft_id)
        assert head.source == source
        assert head.metadata.source_sha256 == second.source_sha256
        assert await drafts.read_revision(_EDITOR, first.draft_id, first.revision_id) == DraftRevision(first, literal)
        assert await drafts.read_revision(_EDITOR, first.draft_id, second.revision_id) == DraftRevision(second, source)


async def test_independent_sqlite_connections_cannot_both_append_to_same_head(tmp_path: Path) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    async with _drafts(database_path) as left, _drafts(database_path) as right:
        first = await left.create(_CREATOR, "first")
        results = await gather(
            left.save_revision(_CREATOR, first.draft_id, first.revision_id, "left"),
            right.save_revision(_EDITOR, first.draft_id, first.revision_id, "right"),
        )
        winners = [result for result in results if isinstance(result, DraftReceipt)]

        assert len(winners) == 1
        assert sum(isinstance(result, DraftHeadChanged) for result in results) == 1
        head = await left.read_draft(_CREATOR, first.draft_id)
        assert head.metadata.head_revision_id == winners[0].revision_id
        assert head.metadata.created_by == _CREATOR.author
        expected_source = "left" if results[0] == winners[0] else "right"
        assert head.source == expected_source
        assert head.metadata.source_sha256 == sha256(expected_source.encode()).hexdigest()
        assert head.metadata.head_authored_by == (_CREATOR.author if expected_source == "left" else _EDITOR.author)


async def test_sqlite_failed_head_update_rolls_back_new_revision(tmp_path: Path) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    async with _drafts(database_path) as drafts:
        first = await drafts.create(_CREATOR, "original")
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER reject_draft_head_update BEFORE UPDATE ON sdk_connector_drafts "
                "BEGIN SELECT RAISE(ABORT, 'private storage diagnostic'); END"
            )

        with pytest.raises(sqlite3.IntegrityError):
            await drafts.save_revision(_CREATOR, first.draft_id, first.revision_id, "replacement")

        with closing(sqlite3.connect(database_path)) as connection, connection:
            revision_ids = connection.execute("SELECT revision_id FROM sdk_connector_revisions").fetchall()
            assert revision_ids == [(str(first.revision_id),)]
            actors = connection.execute("SELECT revision_id FROM sdk_connector_revision_actors").fetchall()
            assert actors == revision_ids
            connection.execute("DROP TRIGGER reject_draft_head_update")
        confirmed = await drafts.save_revision(_CREATOR, first.draft_id, first.revision_id, "replacement")
        assert isinstance(confirmed, DraftReceipt)
        assert (await drafts.read_revision(_CREATOR, first.draft_id, confirmed.revision_id)).source == "replacement"


async def test_sqlite_failed_first_revision_attribution_rolls_back_shared_draft(tmp_path: Path) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    async with _drafts(database_path) as drafts:
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute("DROP TABLE sdk_connector_revision_actors")
        with pytest.raises(DraftWriteUnconfirmed, match=r"^Could not confirm the draft write$"):
            await drafts.create(_CREATOR, "source")
        assert await drafts.list_drafts(_CREATOR, 1, None) == DraftPage((), EndOfDraftPage())
        with closing(sqlite3.connect(database_path)) as connection:
            assert connection.execute("SELECT revision_id FROM sdk_connector_revisions").fetchall() == []


async def test_sqlite_upgrade_hides_unmarked_drafts_from_all_authoring_and_preserves_legacy_pin(tmp_path: Path) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    draft_id, revision_id, connector_id = uuid4(), uuid4(), uuid4()
    source = "  ancien æ\r\n"
    digest = sha256(source.encode()).hexdigest()
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute(
            "CREATE TABLE portable_connector_drafts (draft_id TEXT NOT NULL PRIMARY KEY, issuer TEXT NOT NULL, "
            "subject TEXT NOT NULL, head_revision_id TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE portable_connector_revisions (draft_id TEXT NOT NULL, revision_id TEXT NOT NULL, "
            "source TEXT NOT NULL, source_sha256 TEXT NOT NULL, PRIMARY KEY (draft_id, revision_id))"
        )
        connection.execute(
            "INSERT INTO portable_connector_drafts VALUES (?, ?, ?, ?)",
            (str(draft_id), _CREATOR.author.issuer, _CREATOR.author.subject, str(revision_id)),
        )
        connection.execute(
            "INSERT INTO portable_connector_revisions VALUES (?, ?, ?, ?)", (str(draft_id), str(revision_id), source, digest),
        )
        connection.execute(
            "CREATE TABLE portable_managed_connectors (draft_id TEXT NOT NULL PRIMARY KEY, connector_id TEXT NOT NULL, "
            "revision_id TEXT NOT NULL, source_sha256 TEXT NOT NULL, profile_id TEXT NOT NULL, status TEXT NOT NULL, "
            "declared_connector_id TEXT NOT NULL, display_name TEXT NOT NULL, description TEXT NOT NULL, "
            "configuration_schema_json TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO portable_managed_connectors VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(draft_id), str(connector_id), str(revision_id), digest, "legacy-profile", "inactive", "legacy", "Legacy", "", "{}"),
        )

    summary = DraftValidationSummary("valid", "legacy-profile")
    async with _drafts(database_path) as drafts:
        for administrator in (_CREATOR, _EDITOR):
            assert await drafts.list_drafts(administrator, 1, None) == DraftPage((), EndOfDraftPage())
            with pytest.raises(DraftRevisionNotFound, match=r"^Draft or revision not found$"):
                await drafts.read_draft(administrator, draft_id)
            with pytest.raises(DraftRevisionNotFound, match=r"^Draft or revision not found$"):
                await drafts.read_revision(administrator, draft_id, revision_id)
            with pytest.raises(DraftRevisionNotFound, match=r"^Draft or revision not found$"):
                await drafts.save_revision(administrator, draft_id, revision_id, "replacement")
            with pytest.raises(DraftRevisionNotFound, match=r"^Draft or revision not found$"):
                await drafts.record_validation(administrator, DraftReceipt(draft_id, revision_id, digest), summary)
        shared = await drafts.create(_EDITOR, "shared source")
        page = await drafts.list_drafts(_CREATOR, 1, None)
        assert tuple(item.draft_id for item in page.drafts) == (shared.draft_id,)
        assert page.next_after_draft_id == EndOfDraftPage()

    runtime = await prepared_sqlite_runtime(database_path)
    try:
        reader = DatabasePinnedSdkSourceReader(runtime.database)
        with pytest.raises(PinnedSdkSourceUnavailable):
            await reader.read_pinned_bundle(connector_id)
    finally:
        await runtime.shutdown()


async def test_sqlite_validation_summary_is_durable_and_failed_replacement_keeps_its_recorder(tmp_path: Path) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    confirmed = DraftValidationSummary("invalid", "first-profile")
    async with _drafts(database_path) as drafts:
        receipt = await drafts.create(_CREATOR, "source")
        await drafts.record_validation(_CREATOR, receipt, DraftValidationSummary("valid", "initial"))
        await drafts.record_validation(_EDITOR, receipt, confirmed)
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER reject_validation_update BEFORE UPDATE ON sdk_connector_revision_validations "
                "BEGIN SELECT RAISE(ABORT, 'private validation failure'); END"
            )
        with pytest.raises(sqlite3.IntegrityError):
            await drafts.record_validation(
                _CREATOR, receipt, DraftValidationSummary("valid", "new-profile"),
            )

    async with _drafts(database_path) as drafts:
        head = await drafts.read_draft(_CREATOR, receipt.draft_id)
        assert head.metadata.validation == confirmed
        assert (await drafts.list_drafts(_EDITOR, 1, None)).drafts == (head.metadata,)
    with closing(sqlite3.connect(database_path)) as connection:
        assert connection.execute("SELECT issuer, subject FROM sdk_connector_revision_validations").fetchall() == [
            (_EDITOR.author.issuer, _EDITOR.author.subject),
        ]


async def test_sqlite_unavailable_revision_preflight_does_not_attempt_a_validation_write(tmp_path: Path) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    async with _drafts(database_path) as drafts:
        receipt = await drafts.create(_CREATOR, "original")
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute("DROP TABLE sdk_connector_revisions")
        with pytest.raises(DraftReadUnavailable, match="no write was attempted"):
            await drafts.record_validation(
                _EDITOR, receipt, DraftValidationSummary("valid", "profile"),
            )
        with closing(sqlite3.connect(database_path)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM sdk_connector_revision_validations").fetchone() == (0,)


async def test_sqlite_missing_shared_head_author_is_not_reported_as_unknown(tmp_path: Path) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    async with _drafts(database_path) as drafts:
        receipt = await drafts.create(_CREATOR, "source")
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute("DELETE FROM sdk_connector_revision_actors")
        with pytest.raises(DraftReadUnavailable):
            await drafts.read_draft(_EDITOR, receipt.draft_id)
        with pytest.raises(DraftReadUnavailable):
            await drafts.list_drafts(_EDITOR, 1, None)


async def test_sqlite_unreadable_validation_metadata_is_not_reported_as_absent(tmp_path: Path) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    async with _drafts(database_path) as drafts:
        first = await drafts.create(_CREATOR, "source")
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute("DROP TABLE sdk_connector_revision_validations")
        with pytest.raises(DraftReadUnavailable):
            await drafts.read_draft(_EDITOR, first.draft_id)
        with pytest.raises(DraftReadUnavailable):
            await drafts.list_drafts(_EDITOR, 1, None)


async def test_sqlite_head_read_remains_coherent_when_an_editor_saves_mid_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "drafts.sqlite3"
    async with _drafts(database_path) as reader, _drafts(database_path) as writer:
        first = await reader.create(_CREATOR, "first")
        original_metadata = draft_store_module.find_draft_metadata

        async def edit_before_projecting_metadata(
            session: ReadSession, draft: DraftRow, source_sha256: str,
        ) -> DraftMetadata | DraftReadFailure:
            saved = await writer.save_revision(_EDITOR, first.draft_id, first.revision_id, "replacement")
            assert isinstance(saved, DraftReceipt)
            await writer.record_validation(
                _EDITOR, first, DraftValidationSummary("valid", "new-profile"),
            )
            return await original_metadata(session, draft, source_sha256)

        with monkeypatch.context() as patch:
            patch.setattr(draft_store_module, "find_draft_metadata", edit_before_projecting_metadata)
            head = await reader.read_draft(_CREATOR, first.draft_id)

        assert head.source == "first"
        assert head.metadata == DraftMetadata(
            first.draft_id, "shared", first.revision_id, first.source_sha256, _CREATOR.author, _CREATOR.author, NoDraftValidation(),
        )
        assert (await reader.read_draft(_CREATOR, first.draft_id)).source == "replacement"
