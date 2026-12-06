from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation, ValidationChecks, ValidationOutcome
from umbod.core.connectors.portable.draft_validation.models import ValidatedManifestSnapshot, ValidatedSource
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    NoDraftValidation,
    PortableConnectorDrafts,
)
from umbod.core.connectors.portable.managed import (
    ManagedHttpTargetDeclaration, ManagedSubmissionConflict, PortableConnectorSubmit,
    UnsupportedManagedConfiguration, UnsupportedManagedManifest,
)
from umbod.core.connectors.portable.managed.models import (
    InactiveConnectorSnapshot,
    ManagedConnectorReceipt,
    PortableConnectorSubmission,
)
from umbod.core.connectors.portable.managed.ports import (
    ManagedConnectorStore,
    ManagedSubmissionLookupUnavailable,
    ManagedSubmissionMissing,
)
from umbod.core.connectors.portable.managed.store import DatabaseManagedConnectorStore
from umbod.core.persistence import Database, DatabaseSession, ReadSession, TransactionMode


@dataclass
class _SourceValidator:
    profile_id: str
    manifest: ValidatedManifestSnapshot

    async def validate(self, source: str) -> ValidationOutcome:
        checks = ValidationChecks("passed", "passed", "passed", "not_checked")
        if source != "validated source":
            return ValidationOutcome("invalid", checks, (), False)
        return ValidatedSource("valid", checks, (), False, self.manifest)


class _ManagedStore:
    def __init__(self) -> None:
        self.submissions: list[PortableConnectorSubmission] = []
        self.receipts: list[ManagedConnectorReceipt] = []

    async def find_submission(self, revision: DraftReceipt) -> ManagedConnectorReceipt | ManagedSubmissionMissing:
        for submission, receipt in zip(self.submissions, self.receipts, strict=True):
            if submission.revision.draft_id == revision.draft_id:
                if submission.revision != revision:
                    raise ManagedSubmissionConflict()
                return receipt
        return ManagedSubmissionMissing.NOT_SUBMITTED

    async def submit(self, submission: PortableConnectorSubmission) -> ManagedConnectorReceipt:
        self.submissions.append(submission)
        receipt = ManagedConnectorReceipt(uuid4(), submission.revision.revision_id, "inactive")
        self.receipts.append(receipt)
        return receipt


_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://authors.example", "author"))
_SUBMITTER = AdministratorDraftAuthor(DraftAuthor("https://submitters.example", "submitter"))


@pytest_asyncio.fixture
async def drafts() -> AsyncIterator[PortableConnectorDrafts]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield PortableConnectorDrafts(DatabaseDraftStore(runtime.database))
    finally:
        await runtime.shutdown()


def _manifest(version: Literal[1, 2], targets: dict[str, str]) -> ValidatedManifestSnapshot:
    return ValidatedManifestSnapshot(
        manifest_version=version,
        http_targets=targets,
        connector_id="connector",
        display_name="Connector",
        description="Portable connector",
        capability_description="Tools for offline connector validation",
        configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
        tools=(),
    )


def _submission_service(
    drafts: PortableConnectorDrafts, store: ManagedConnectorStore, manifest: ValidatedManifestSnapshot,
) -> PortableConnectorSubmit:
    validation = PortableDraftValidation(drafts, _SourceValidator("profile", manifest), 1)
    return PortableConnectorSubmit(drafts, lambda: validation, store)


@pytest.mark.parametrize("version,targets", [(1, {}), (2, {"tracker": "Read issues"})])
@pytest.mark.asyncio
async def test_exact_non_head_submission_is_inactive_and_idempotent(
    drafts: PortableConnectorDrafts, version: Literal[1, 2], targets: dict[str, str],
) -> None:
    revision = await drafts.create(_AUTHOR, "validated source")
    next_revision = await drafts.save_revision(_AUTHOR, revision.draft_id, revision.revision_id, "unvalidated source")
    store = _ManagedStore()
    submission = _submission_service(drafts, store, _manifest(version, targets))

    receipt = await submission.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert store.submissions[0].submitted_by == _SUBMITTER.author
    assert receipt.revision_id == revision.revision_id
    assert receipt.status == "inactive"
    assert store.submissions[0].snapshot.http_targets == tuple(
        ManagedHttpTargetDeclaration(target_id=target_id, description=description)
        for target_id, description in targets.items()
    )
    assert await submission.submit(_AUTHOR, revision.draft_id, revision.revision_id) == receipt
    with pytest.raises(ManagedSubmissionConflict):
        await submission.submit(_AUTHOR, revision.draft_id, next_revision.revision_id)
    assert len(store.submissions) == 1


@dataclass(frozen=True)
class _StoredSubmission:
    database: Database
    submitted_revision: DraftReceipt
    conflicting_revision: DraftReceipt
    receipt: ManagedConnectorReceipt


@pytest_asyncio.fixture
async def stored_submission() -> AsyncIterator[_StoredSubmission]:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
        first = await drafts.create(_AUTHOR, "validated source")
        second = await drafts.save_revision(_AUTHOR, first.draft_id, first.revision_id, "another source")
        store = DatabaseManagedConnectorStore(database)
        assert await store.find_submission(first) is ManagedSubmissionMissing.NOT_SUBMITTED
        receipt = await _submission_service(drafts, store, _manifest(1, {})).submit(
            _SUBMITTER, first.draft_id, first.revision_id,
        )
        yield _StoredSubmission(database, first, second, receipt)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_submission_lookup_distinguishes_existing_receipt_from_conflicting_revision(
    stored_submission: _StoredSubmission,
) -> None:
    store = DatabaseManagedConnectorStore(stored_submission.database)

    assert await store.find_submission(stored_submission.submitted_revision) == stored_submission.receipt
    with pytest.raises(ManagedSubmissionConflict):
        await store.find_submission(stored_submission.conflicting_revision)


@pytest.mark.asyncio
async def test_submission_lookup_exit_failure_takes_precedence_over_a_revision_conflict(
    stored_submission: _StoredSubmission,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = stored_submission.database
    read_session = database.read_session

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
            raise RuntimeError("Private lookup failure")

    monkeypatch.setattr(database, "read_session", failing_read_session)
    with pytest.raises(ManagedSubmissionLookupUnavailable) as failure:
        await DatabaseManagedConnectorStore(database).find_submission(stored_submission.conflicting_revision)

    assert not str(failure.value)


@pytest.mark.asyncio
async def test_conflicting_submission_raises_inside_the_write_transaction(
    stored_submission: _StoredSubmission, monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = stored_submission.database
    write_session = database.session
    rollbacks: list[ManagedSubmissionConflict] = []

    @asynccontextmanager
    async def observe_write_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        try:
            async with write_session(mode=mode) as session:
                yield session
        except ManagedSubmissionConflict as error:
            rollbacks.append(error)
            raise

    monkeypatch.setattr(database, "session", observe_write_session)
    store = DatabaseManagedConnectorStore(database)
    manifest = _manifest(1, {})
    replacement = PortableConnectorSubmission(
        revision=stored_submission.conflicting_revision,
        profile_id="profile",
        snapshot=InactiveConnectorSnapshot(
            declared_connector_id=manifest.connector_id,
            display_name=manifest.display_name,
            description=manifest.description,
            configuration_schema_json=manifest.configuration_schema_json,
            tools=(),
            capability_description=manifest.capability_description,
            http_targets=(),
        ),
        submitted_by=_SUBMITTER.author,
    )

    with pytest.raises(ManagedSubmissionConflict) as failure:
        await store.submit(replacement)

    assert rollbacks == [failure.value]
    assert await store.find_submission(stored_submission.submitted_revision) == stored_submission.receipt


@pytest.mark.asyncio
async def test_submission_validation_does_not_record_an_explicit_summary(drafts: PortableConnectorDrafts) -> None:
    revision = await drafts.create(_AUTHOR, "validated source")
    submission = _submission_service(drafts, _ManagedStore(), _manifest(1, {}))

    await submission.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert (await drafts.read_draft(_AUTHOR, revision.draft_id)).metadata.validation == NoDraftValidation()


@pytest.mark.parametrize("updates,error", [
    ({"http_targets": {}}, UnsupportedManagedManifest),
    ({"manifest_version": 1}, UnsupportedManagedManifest),
    ({"manifest_version": 3}, UnsupportedManagedManifest),
    ({"http_targets": {"https://example.invalid": "Read issues"}}, UnsupportedManagedManifest),
    ({"display_name": " "}, UnsupportedManagedManifest),
    ({"configuration_schema_json": '{"type":"array"}'}, UnsupportedManagedConfiguration),
])
@pytest.mark.asyncio
async def test_submission_rejects_unsupported_managed_manifest_without_writing(
    drafts: PortableConnectorDrafts,
    updates: dict[str, object],
    error: type[UnsupportedManagedManifest] | type[UnsupportedManagedConfiguration],
) -> None:
    revision = await drafts.create(_AUTHOR, "validated source")
    manifest = _manifest(2, {"tracker": "Read issues"}).model_copy(update=updates)
    store = _ManagedStore()
    service = _submission_service(drafts, store, manifest)

    with pytest.raises(error):
        await service.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert not store.submissions
