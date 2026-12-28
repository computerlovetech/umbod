import json
from asyncio import CancelledError
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Literal
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.connectors.sdk.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.sdk.draft_validation import (
    DraftValidationUnavailable, SdkDraftValidation, ValidationChecks, ValidationOutcome,
)
from umbod.core.connectors.sdk.draft_validation.models import (
    AbsentOutputSchema, ValidatedManifestSnapshot, ValidatedPromptSnapshot, ValidatedSource, ValidatedToolSnapshot,
)
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    NoDraftValidation,
    SdkConnectorDrafts,
)
from umbod.core.connectors.sdk.managed import (
    ManagedHttpTargetDeclaration, ManagedSubmissionConflict, ManagedSubmissionInvalidRevision, SdkConnectorSubmit,
    UnsupportedManagedConfiguration, UnsupportedManagedManifest,
)
from umbod.core.connectors.sdk.managed.models import (
    InactiveConnectorSnapshot,
    ManagedConnectorReceipt,
    SdkConnectorSubmission,
)
from umbod.core.connectors.sdk.managed.ports import (
    ManagedConnectorStore,
    ManagedSubmissionLookupResult,
    ManagedSubmissionLookupUnavailable,
    ManagedSubmissionMissing,
    ManagedSubmissionWriteResult,
    ManagedSubmissionWriteUnconfirmed,
)
from umbod.core.connectors.sdk.managed.schema import DRAFT_ID, MANAGED_CONNECTOR_TABLE, ManagedConnectorKey
from umbod.core.connectors.sdk.source import encode_source, make_source
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)


@dataclass
class _SourceValidator:
    profile_id: str
    manifest: ValidatedManifestSnapshot

    async def validate(self, source: str) -> ValidationOutcome:
        if source == "inconclusive source":
            checks = ValidationChecks("not_checked", "not_checked", "not_checked", "not_checked")
            return ValidationOutcome("inconclusive", checks, (), False)
        checks = ValidationChecks("passed", "passed", "passed", "not_checked")
        if source != "validated source":
            return ValidationOutcome("invalid", checks, (), False)
        return ValidatedSource("valid", checks, (), False, self.manifest)


class _ManagedStore:
    def __init__(self) -> None:
        self.submissions: list[SdkConnectorSubmission] = []
        self.receipts: list[ManagedConnectorReceipt] = []

    async def find_submission(self, revision: DraftReceipt) -> ManagedSubmissionLookupResult:
        for submission, receipt in zip(self.submissions, self.receipts, strict=True):
            if submission.revision.draft_id == revision.draft_id:
                if submission.revision.revision_id != revision.revision_id:
                    return ManagedSubmissionConflict.DIFFERENT_REVISION
                if submission.revision.source_sha256 != revision.source_sha256:
                    raise ManagedSubmissionLookupUnavailable()
                return receipt
        return ManagedSubmissionMissing.NOT_SUBMITTED

    async def submit(self, submission: SdkConnectorSubmission) -> ManagedSubmissionWriteResult:
        existing = await self.find_submission(submission.revision)
        if not isinstance(existing, ManagedSubmissionMissing):
            return existing
        self.submissions.append(submission)
        receipt = ManagedConnectorReceipt(uuid4(), submission.revision.revision_id, "inactive")
        self.receipts.append(receipt)
        return receipt


_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://authors.example", "author"))
_SUBMITTER = AdministratorDraftAuthor(DraftAuthor("https://submitters.example", "submitter"))


@pytest_asyncio.fixture
async def drafts() -> AsyncIterator[SdkConnectorDrafts]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield SdkConnectorDrafts(DatabaseDraftStore(runtime.database))
    finally:
        await runtime.shutdown()


def _manifest(targets: dict[str, str]) -> ValidatedManifestSnapshot:
    return ValidatedManifestSnapshot(
        manifest_version=2,
        http_targets=targets,
        connector_id="connector",
        display_name="Connector",
        description="SDK connector",
        capability_description="Tools for offline connector validation",
        configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
        tools=tool_capabilities("read", "Read", {}).tools,
        configuration_check_handler_id="configuration_check",
    )


def _submission_service(
    drafts: SdkConnectorDrafts, store: ManagedConnectorStore, manifest: ValidatedManifestSnapshot,
) -> SdkConnectorSubmit:
    validation = SdkDraftValidation(drafts, _SourceValidator("profile", manifest), 1)
    return SdkConnectorSubmit(drafts, lambda: validation, store)


@pytest.mark.parametrize("targets", [{}, {"tracker": "Read issues"}])
@pytest.mark.asyncio
async def test_exact_non_head_submission_is_inactive_and_idempotent(
    drafts: SdkConnectorDrafts, targets: dict[str, str],
) -> None:
    revision = await drafts.create(_AUTHOR, "validated source")
    next_revision = await drafts.save_revision(_AUTHOR, revision.draft_id, revision.revision_id, "unvalidated source")
    assert isinstance(next_revision, DraftReceipt)
    store = _ManagedStore()
    submission = _submission_service(drafts, store, _manifest(targets))

    receipt = await submission.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert isinstance(receipt, ManagedConnectorReceipt)
    assert store.submissions[0].submitted_by == _SUBMITTER.author
    assert receipt.revision_id == revision.revision_id
    assert receipt.status == "inactive"
    assert store.submissions[0].snapshot.targets.for_kind(HTTP_INVENTORY).declarations == tuple(
        ManagedHttpTargetDeclaration(target_id=target_id, description=description)
        for target_id, description in targets.items()
    )
    assert await submission.submit(_AUTHOR, revision.draft_id, revision.revision_id) == receipt
    assert await submission.submit(_AUTHOR, revision.draft_id, next_revision.revision_id) is (
        ManagedSubmissionConflict.DIFFERENT_REVISION
    )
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
        drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
        first = await drafts.create(_AUTHOR, "validated source")
        second = await drafts.save_revision(_AUTHOR, first.draft_id, first.revision_id, "another source")
        assert isinstance(second, DraftReceipt)
        store = DatabaseManagedConnectorStore(database)
        assert await store.find_submission(first) is ManagedSubmissionMissing.NOT_SUBMITTED
        receipt = await _submission_service(drafts, store, _manifest({})).submit(
            _SUBMITTER, first.draft_id, first.revision_id,
        )
        assert isinstance(receipt, ManagedConnectorReceipt)
        yield _StoredSubmission(database, first, second, receipt)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_submission_lookup_distinguishes_existing_receipt_from_conflicting_revision(
    stored_submission: _StoredSubmission,
) -> None:
    store = DatabaseManagedConnectorStore(stored_submission.database)

    assert await store.find_submission(stored_submission.submitted_revision) == stored_submission.receipt
    assert await store.find_submission(stored_submission.conflicting_revision) is ManagedSubmissionConflict.DIFFERENT_REVISION


@pytest.mark.parametrize(("error", "submitted"), [
    pytest.param(PersistenceOperationError("Private lookup failure"), True, id="operation-on-conflict"),
    pytest.param(PersistenceBusyError("Private lookup failure"), False, id="busy-on-missing"),
    pytest.param(
        PersistenceDecodingError("managed", "revision", ValueError("Private lookup failure")),
        True,
        id="decoding-on-conflict",
    ),
])
@pytest.mark.asyncio
async def test_submission_lookup_exit_failure_takes_precedence_over_lookup_results(
    stored_submission: _StoredSubmission,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    submitted: bool,
) -> None:
    database = stored_submission.database
    read_session = database.read_session
    conflicting = stored_submission.conflicting_revision
    revision = conflicting if submitted else replace(conflicting, draft_id=uuid4())

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
            raise error

    monkeypatch.setattr(database, "read_session", failing_read_session)
    with pytest.raises(ManagedSubmissionLookupUnavailable) as failure:
        await DatabaseManagedConnectorStore(database).find_submission(revision)

    assert not str(failure.value)
    assert failure.value.__suppress_context__


@pytest.mark.parametrize("error_type", [RuntimeError, ValueError, CancelledError])
@pytest.mark.asyncio
async def test_submission_lookup_propagates_unexpected_errors_and_cancellation(
    stored_submission: _StoredSubmission,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[BaseException],
) -> None:
    database = stored_submission.database
    read_session = database.read_session
    error = error_type("Original failure")

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
            raise error

    monkeypatch.setattr(database, "read_session", failing_read_session)
    with pytest.raises(error_type) as failure:
        await DatabaseManagedConnectorStore(database).find_submission(stored_submission.submitted_revision)

    assert failure.value is error


@pytest.mark.parametrize(("field", "value", "requested_revision"), [
    ("revision_id", "bad revision", "conflicting_revision"),
    ("connector_id", "bad connector", "conflicting_revision"),
    ("status", "bad status", "conflicting_revision"),
    ("source_sha256", "bad digest", "conflicting_revision"),
    ("source_sha256", "0" * 64, "submitted_revision"),
])
@pytest.mark.asyncio
async def test_submission_lookup_treats_malformed_evidence_as_unavailable(
    stored_submission: _StoredSubmission,
    field: str,
    value: str,
    requested_revision: Literal["conflicting_revision", "submitted_revision"],
) -> None:
    database = stored_submission.database
    draft_id = str(stored_submission.submitted_revision.draft_id)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        row = await session.find_one(MANAGED_CONNECTOR_TABLE, Query(Equals(DRAFT_ID, draft_id), AllFields(), Unordered()))
        assert row is not None
        await session.upsert(
            MANAGED_CONNECTOR_TABLE,
            UpsertCommand(key=ManagedConnectorKey(draft_id=draft_id), row=row.model_copy(update={field: value})),
        )

    revision = getattr(stored_submission, requested_revision)
    store = DatabaseManagedConnectorStore(database)
    with pytest.raises(ManagedSubmissionLookupUnavailable) as failure:
        await store.find_submission(revision)

    assert not str(failure.value)
    with pytest.raises(ManagedSubmissionLookupUnavailable):
        await store.submit(_proposal(revision))
    async with database.read_session() as session:
        current = await session.find_one(MANAGED_CONNECTOR_TABLE, Query(Equals(DRAFT_ID, draft_id), AllFields(), Unordered()))
    assert current == row.model_copy(update={field: value})


@pytest.mark.asyncio
async def test_submission_rechecks_helper_bytes_before_creating_a_managed_pin(
    catalog_database: Database, replace_source_bytes: Callable[[Database, DraftReceipt, str], Awaitable[None]],
) -> None:
    drafts = SdkConnectorDrafts(DatabaseDraftStore(catalog_database))
    receipt = await drafts.create(_AUTHOR, make_source("entry", {"helper.py": "value = 1"}))
    proposal = _proposal(receipt)
    store = DatabaseManagedConnectorStore(catalog_database)
    await replace_source_bytes(catalog_database, receipt, encode_source(make_source("entry", {"helper.py": "value = 2"})))

    with pytest.raises(ManagedSubmissionLookupUnavailable):
        await store.submit(proposal)
    assert await store.find_submission(receipt) is ManagedSubmissionMissing.NOT_SUBMITTED


@pytest.mark.asyncio
async def test_conflicting_submission_leaves_original_receipt_after_serialized_recheck(
    stored_submission: _StoredSubmission, monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = stored_submission.database
    write_session = database.session
    completed_modes: list[TransactionMode] = []

    @asynccontextmanager
    async def observe_write_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with write_session(mode=mode) as session:
            yield session
        completed_modes.append(mode)

    monkeypatch.setattr(database, "session", observe_write_session)
    store = DatabaseManagedConnectorStore(database)
    result = await store.submit(_proposal(stored_submission.conflicting_revision))

    assert result is ManagedSubmissionConflict.DIFFERENT_REVISION
    assert completed_modes == [TransactionMode.SERIALIZED_WRITE]
    assert await store.find_submission(stored_submission.submitted_revision) == stored_submission.receipt


@pytest.mark.parametrize("attempts_write", [False, True], ids=["conflict", "new-submission"])
@pytest.mark.asyncio
async def test_submission_transaction_exit_failure_distinguishes_lookup_from_write(
    stored_submission: _StoredSubmission, monkeypatch: pytest.MonkeyPatch, attempts_write: bool,
) -> None:
    database = stored_submission.database
    revision = stored_submission.conflicting_revision
    if attempts_write:
        revision = await SdkConnectorDrafts(DatabaseDraftStore(database)).create(_AUTHOR, "validated source")
    write_session = database.session

    @asynccontextmanager
    async def failing_write_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with write_session(mode=mode) as session:
            yield session
            raise PersistenceOperationError("Private transaction exit failure")

    monkeypatch.setattr(database, "session", failing_write_session)
    store = DatabaseManagedConnectorStore(database)
    expected_error = ManagedSubmissionWriteUnconfirmed if attempts_write else ManagedSubmissionLookupUnavailable
    with pytest.raises(expected_error) as failure:
        await store.submit(_proposal(revision))

    assert not str(failure.value)
    expected_lookup = (
        ManagedSubmissionMissing.NOT_SUBMITTED if attempts_write else ManagedSubmissionConflict.DIFFERENT_REVISION
    )
    assert await store.find_submission(revision) is expected_lookup


def _proposal(revision: DraftReceipt) -> SdkConnectorSubmission:
    manifest = _manifest({})
    return SdkConnectorSubmission(
        revision=revision,
        profile_id="profile",
        snapshot=InactiveConnectorSnapshot(
            declared_connector_id=manifest.connector_id,
            display_name=manifest.display_name,
            description=manifest.description,
            configuration_schema_json=manifest.configuration_schema_json,
            capabilities=tool_capabilities("read", "Read", {}),
            capability_description=manifest.capability_description,
            targets=http_inventory(),
        ),
        submitted_by=_SUBMITTER.author,
    )

@pytest.mark.asyncio
async def test_submission_validation_does_not_record_an_explicit_summary(drafts: SdkConnectorDrafts) -> None:
    revision = await drafts.create(_AUTHOR, "validated source")
    submission = _submission_service(drafts, _ManagedStore(), _manifest({}))

    await submission.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert (await drafts.read_draft(_AUTHOR, revision.draft_id)).metadata.validation == NoDraftValidation()


@pytest.mark.asyncio
async def test_invalid_revision_returns_pre_write_rejection(drafts: SdkConnectorDrafts) -> None:
    revision = await drafts.create(_AUTHOR, "invalid source")
    store = _ManagedStore()
    service = _submission_service(drafts, store, _manifest({}))

    result = await service.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert result is ManagedSubmissionInvalidRevision.INVALID_REVISION
    assert not store.submissions


@pytest.mark.asyncio
async def test_inconclusive_validation_remains_unavailable_without_writing(drafts: SdkConnectorDrafts) -> None:
    revision = await drafts.create(_AUTHOR, "inconclusive source")
    store = _ManagedStore()
    service = _submission_service(drafts, store, _manifest({}))

    with pytest.raises(DraftValidationUnavailable, match="Could not confirm offline validation for submission"):
        await service.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert not store.submissions


@pytest.mark.parametrize("version,targets", [(1, {}), (1, {"tracker": "Read issues"}), (3, {}), (4, {})])
def test_manifest_snapshot_rejects_unsupported_versions(version: int, targets: dict[str, str]) -> None:
    manifest = _manifest(targets).model_dump()
    manifest["manifest_version"] = version

    with pytest.raises(ValidationError, match="manifest_version"):
        ValidatedManifestSnapshot.model_validate(manifest)


@pytest.mark.asyncio
async def test_mixed_submission_cannot_store_just_the_tool(
    drafts: SdkConnectorDrafts, prompt: ValidatedPromptSnapshot,
) -> None:
    revision = await drafts.create(_AUTHOR, "validated source")
    tool = ValidatedToolSnapshot(
        operation_name="read", handler_id="tool:read", upload="", description="Read", input_schema={"type": "object"},
        output_schema=AbsentOutputSchema(state="absent"),
    )
    manifest = _manifest({}).model_copy(update={"manifest_version": 3, "prompts": (prompt,), "tools": (tool,)})
    store = _ManagedStore()

    result = await _submission_service(drafts, store, manifest).submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert isinstance(result, ManagedConnectorReceipt)
    assert store.submissions[0].snapshot.capabilities.prompts == (prompt,)
    assert store.submissions[0].snapshot.capabilities.tools == (tool,)


def _configuration_schema(name: str, definition: dict[str, object]) -> dict[str, object]:
    return {"configuration_schema_json": json.dumps({
        "type": "object", "properties": {name: definition}, "required": [name], "additionalProperties": False,
    })}


@pytest.mark.parametrize("updates,error", [
    ({"http_targets": {"https://example.invalid": "Read issues"}}, UnsupportedManagedManifest),
    ({"tools": ()}, UnsupportedManagedManifest),
    ({"display_name": " "}, UnsupportedManagedManifest),
    ({"configuration_schema_json": '{"type":"array"}'}, UnsupportedManagedConfiguration),
    *[
        pytest.param(_configuration_schema(name, {"type": "string", "title": "Workspace"}), UnsupportedManagedConfiguration, id=name)
        for name in ("secret_token", "constructor", "requestSubmit", "checkValidity", "reportValidity")
    ],
    *[
        pytest.param(_configuration_schema("workspace", definition), UnsupportedManagedConfiguration, id=case)
        for case, definition in (
            ("object-field", {"type": "object"}),
            ("embedded-default", {"type": "string", "default": "private-source-marker", "minLength": 1}),
            ("excessive-minimum", {"type": "string", "minLength": 10000}),
            ("credential-label", {"type": "string", "title": "Database password"}),
            ("reference", {"type": "string", "$ref": "#"}),
        )
    ],
    pytest.param(
        {"configuration_schema_json": '{"type":"object","properties":{},"additionalProperties":true}'},
        UnsupportedManagedConfiguration, id="open-schema",
    ),
])
@pytest.mark.asyncio
async def test_submission_rejects_unsupported_managed_manifest_without_writing(
    drafts: SdkConnectorDrafts,
    updates: dict[str, object],
    error: type[UnsupportedManagedManifest] | type[UnsupportedManagedConfiguration],
) -> None:
    revision = await drafts.create(_AUTHOR, "validated source")
    manifest = _manifest({"tracker": "Read issues"}).model_copy(update=updates)
    store = _ManagedStore()
    service = _submission_service(drafts, store, manifest)

    with pytest.raises(error):
        await service.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert not store.submissions
