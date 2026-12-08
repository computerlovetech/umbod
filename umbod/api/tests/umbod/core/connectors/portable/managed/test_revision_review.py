from asyncio import CancelledError
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from json import loads
from typing import Literal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.portable_revision_application import (
    AUTHOR,
    BASELINE_SOURCE,
    CANDIDATE_SOURCE,
    EDITOR,
    SAVED_VALUES,
    RevisionApplyScenario,
    RevisionTestRuntime,
    mark_configuration_ready,
    prepare_apply_scenario,
)
from umbod.core.connectors.portable.draft_validation import ValidationOutcome
from umbod.core.connectors.portable.drafts import DraftReceipt, NoDraftValidation
from umbod.core.connectors.portable.drafts.schema import (
    DRAFT_TABLE, REVISION_TABLE, SHARED_DRAFT_ID, SHARED_DRAFT_TABLE, DraftKey, DraftRow, RevisionKey, RevisionRow,
)
from umbod.core.connectors.portable.managed.revision_application import RevisionApplyError, RevisionApplyErrorCode, RevisionApplySnapshot
from umbod.core.connectors.portable.managed.revision_application_store import DatabaseRevisionReviewStore
from umbod.core.connectors.portable.managed.revision_comparison import ToolPolicyBlocker
from umbod.core.connectors.portable.managed.revision_inspection import PortableRevisionInspection
from umbod.core.connectors.portable.managed.revision_review import (
    CandidateAvailability, PortableRevisionReview, PortableRevisionStatus, RevisionReviewSnapshot,
)
from umbod.core.connectors.portable.managed.schema import (
    MANAGED_ACTIVE_REVISION_TABLE, MANAGED_READINESS_TABLE, ManagedActiveRevision, ManagedActiveRevisionKey,
    ManagedReadinessKey, ManagedReadinessRow,
)
from umbod.core.connectors.portable.validation import json_snapshot
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyUpdate
from umbod.core.invocation.policy_store import (
    CONNECTOR_INVOCATION_POLICY_TABLE, ConnectorInvocationPolicyRow, ConnectorInvocationPolicyRowKey,
    DatabaseConnectorInvocationPolicyStore,
)
from umbod.core.messaging import DatabaseEventStream
from umbod.core.persistence import (
    DatabaseSession, DeleteQuery, Equals, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
    ReadSession, TransactionMode, UpsertCommand,
)
from umbod.core.publishing.factories import create_connector_publishing_store

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def scenario() -> AsyncIterator[RevisionApplyScenario]:
    persistence = await prepared_inmemory_runtime()
    try:
        yield RevisionApplyScenario(persistence.database, RevisionTestRuntime())
    finally:
        await persistence.shutdown()


async def _enabled() -> bool:
    return True


def _review(scenario: RevisionApplyScenario) -> PortableRevisionReview:
    return PortableRevisionReview(
        DatabaseRevisionReviewStore(scenario.database), PortableRevisionInspection(scenario.drafts, scenario.validation), _enabled,
    )


async def test_status_uses_one_read_session(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    store = DatabaseRevisionReviewStore(scenario.database)
    open_session = scenario.database.read_session
    session_count = 0

    @asynccontextmanager
    async def count_sessions() -> AsyncIterator[ReadSession]:
        nonlocal session_count
        session_count += 1
        async with open_session() as session:
            yield session

    monkeypatch.setattr(scenario.database, "read_session", count_sessions)
    status = await store.read_status(command.connector_id, authoring_enabled=True)

    assert status == PortableRevisionStatus(command.expected_active_revision_id, command.candidate_revision_id, True, True)
    assert session_count == 1


@pytest.mark.parametrize("condition", ["private", "already_active"])
async def test_status_requires_a_shared_pin(scenario: RevisionApplyScenario, condition: str) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    store = DatabaseRevisionReviewStore(scenario.database)
    if condition == "private":
        async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(SHARED_DRAFT_TABLE, DeleteQuery(Equals(SHARED_DRAFT_ID, str(original.draft_id))))
        with pytest.raises(RevisionApplyError) as failure:
            await store.read_status(command.connector_id, authoring_enabled=True)
        assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE
        return

    await scenario.application.apply(EDITOR, command)
    result = await store.read_status(command.connector_id, authoring_enabled=True)
    assert result == PortableRevisionStatus(command.candidate_revision_id, CandidateAvailability.NO_CANDIDATE, True, True)


async def test_status_distinguishes_a_malformed_head_from_no_candidate(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    key = DraftKey(draft_id=str(original.draft_id))
    broken = DraftRow(draft_id=key.draft_id, issuer=AUTHOR.author.issuer, subject=AUTHOR.author.subject, head_revision_id="broken")
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(DRAFT_TABLE, UpsertCommand(key=key, row=broken))

    store = DatabaseRevisionReviewStore(scenario.database)
    with pytest.raises(RevisionApplyError) as failure:
        await store.read_status(command.connector_id, authoring_enabled=True)

    assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE


@pytest.mark.parametrize("error", [
    PersistenceBusyError("private storage diagnostics"),
    PersistenceDecodingError("internal_table", "internal_field", ValueError("private storage diagnostics")),
    PersistenceOperationError("private storage diagnostics"),
])
async def test_status_distinguishes_storage_failure_from_no_candidate(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch, error: Exception,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)

    def unavailable() -> AsyncIterator[ReadSession]:
        raise error

    monkeypatch.setattr(scenario.database, "read_session", unavailable)
    with pytest.raises(RevisionApplyError) as failure:
        await DatabaseRevisionReviewStore(scenario.database).read_status(command.connector_id, authoring_enabled=True)

    assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE
    assert failure.value.__context__ is None


type RevisionRead = Literal["status", "review", "apply"]


async def _read_revision(
    scenario: RevisionApplyScenario, operation: RevisionRead, connector_id: UUID,
) -> PortableRevisionStatus | RevisionReviewSnapshot | RevisionApplySnapshot:
    review = DatabaseRevisionReviewStore(scenario.database)
    match operation:
        case "status":
            return await review.read_status(connector_id, authoring_enabled=True)
        case "review":
            return await review.read_review_snapshot(connector_id)
        case "apply":
            return await scenario.store.read_snapshot(connector_id)


@pytest.mark.parametrize("operation,evidence,expected", [
    ("status", "missing_connector", RevisionApplyErrorCode.CONNECTOR_NOT_FOUND),
    ("review", "missing_connector", RevisionApplyErrorCode.CONNECTOR_NOT_FOUND),
    ("apply", "missing_connector", RevisionApplyErrorCode.CONNECTOR_NOT_FOUND),
    ("review", "not_ready", RevisionApplyErrorCode.NOT_ELIGIBLE),
    ("apply", "not_ready", RevisionApplyErrorCode.NOT_ELIGIBLE),
])
@pytest.mark.parametrize("exit_fails", [False, True])
async def test_expected_read_outcome_requires_a_successful_session_exit(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch, operation: RevisionRead,
    evidence: Literal["missing_connector", "not_ready"], expected: RevisionApplyErrorCode, exit_fails: bool,
) -> None:
    connector_id = uuid4()
    if evidence == "not_ready":
        _, _, command = await prepare_apply_scenario(scenario)
        connector_id = command.connector_id
        await scenario.readiness.begin_configuration_check(connector_id)
    open_session = scenario.database.read_session
    clean_body = False

    @asynccontextmanager
    async def observe_exit() -> AsyncIterator[ReadSession]:
        nonlocal clean_body
        async with open_session() as session:
            yield session
            clean_body = True
            if exit_fails:
                raise PersistenceOperationError("private storage diagnostics")

    monkeypatch.setattr(scenario.database, "read_session", observe_exit)
    with pytest.raises(RevisionApplyError) as failure:
        await _read_revision(scenario, operation, connector_id)

    assert clean_body
    assert failure.value.code == (RevisionApplyErrorCode.UNAVAILABLE if exit_fails else expected)


@pytest.mark.parametrize("operation", ["status", "review", "apply"])
async def test_read_session_cancellation_propagates(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch, operation: RevisionRead,
) -> None:
    open_session = scenario.database.read_session

    @asynccontextmanager
    async def cancel_on_exit() -> AsyncIterator[ReadSession]:
        async with open_session() as session:
            yield session
            raise CancelledError()

    monkeypatch.setattr(scenario.database, "read_session", cancel_on_exit)
    with pytest.raises(CancelledError):
        await _read_revision(scenario, operation, uuid4())


@pytest.mark.parametrize("operation", ["status", "review", "apply"])
async def test_unexpected_read_failure_propagates(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch, operation: RevisionRead,
) -> None:
    unexpected = ValueError("unexpected read failure")

    def fail() -> AsyncIterator[ReadSession]:
        raise unexpected

    monkeypatch.setattr(scenario.database, "read_session", fail)
    with pytest.raises(ValueError, match=r"^unexpected read failure$") as failure:
        await _read_revision(scenario, operation, uuid4())

    assert failure.value is unexpected


@pytest.mark.parametrize("operation", ["status", "review", "apply"])
async def test_revision_reads_report_corrupt_active_pin_as_unavailable(
    scenario: RevisionApplyScenario, operation: RevisionRead,
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    key = ManagedActiveRevisionKey(connector_id=str(command.connector_id))
    row = ManagedActiveRevision(
        connector_id=key.connector_id, revision_id="broken", source_sha256=original.source_sha256, profile_id="profile",
    )
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(MANAGED_ACTIVE_REVISION_TABLE, UpsertCommand(key=key, row=row))

    with pytest.raises(RevisionApplyError) as failure:
        await _read_revision(scenario, operation, command.connector_id)

    assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE


@pytest.mark.parametrize("operation", ["review", "apply"])
async def test_snapshot_reads_report_corrupt_readiness_generation_as_unavailable(
    scenario: RevisionApplyScenario, operation: RevisionRead,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    key = ManagedReadinessKey(connector_id=str(command.connector_id))
    row = ManagedReadinessRow(connector_id=key.connector_id, generation="broken", ready=True)
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(MANAGED_READINESS_TABLE, UpsertCommand(key=key, row=row))

    with pytest.raises(RevisionApplyError) as failure:
        await _read_revision(scenario, operation, command.connector_id)

    assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE


async def test_review_and_apply_do_not_treat_a_corrupt_policy_as_direct(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    key = ConnectorInvocationPolicyRowKey(
        connector_kind="portable", connector_id=portable_permission_id(command.connector_id), operation_name="greet",
    )
    row = ConnectorInvocationPolicyRow(**key.model_dump(), mode="broken", revision=1)
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(CONNECTOR_INVOCATION_POLICY_TABLE, UpsertCommand(key=key, row=row))

    with pytest.raises(RevisionApplyError) as review_failure:
        await DatabaseRevisionReviewStore(scenario.database).read_review_snapshot(command.connector_id)
    with pytest.raises(RevisionApplyError) as apply_failure:
        await scenario.application.apply(EDITOR, command)

    assert review_failure.value.code == apply_failure.value.code == RevisionApplyErrorCode.UNAVAILABLE
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision == original


async def test_only_apply_snapshot_verifies_the_pinned_source_bytes(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    key = RevisionKey(draft_id=str(original.draft_id), revision_id=str(original.revision_id))
    damaged = RevisionRow(
        draft_id=key.draft_id, revision_id=key.revision_id, source="damaged source", source_sha256=original.source_sha256,
    )
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(REVISION_TABLE, UpsertCommand(key=key, row=damaged))

    review = DatabaseRevisionReviewStore(scenario.database)
    status = await review.read_status(command.connector_id, authoring_enabled=True)
    assert status.active_revision_id == original.revision_id
    assert (await review.read_review_snapshot(command.connector_id)).application.active_pin.revision == original
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.store.read_snapshot(command.connector_id)
    assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE


async def test_inspect_validates_only_exact_non_head_pair_without_writes_or_preparation(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    revised = await scenario.drafts.save_revision(EDITOR, original.draft_id, command.candidate_revision_id, "unreviewed later head")
    assert isinstance(revised, DraftReceipt)
    stream = DatabaseEventStream(scenario.database)
    checkpoint = (await stream.list_after(0, 20))[-1].sequence
    before = await scenario.store.read_snapshot(command.connector_id)
    checked_sources: list[str] = []
    validate = scenario.runtime.validate

    async def track_validation(source: str) -> ValidationOutcome:
        checked_sources.append(source)
        return await validate(source)

    def reject_writes(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        pytest.fail("exact-pair review must not open a write session")

    monkeypatch.setattr(scenario.runtime, "validate", track_validation)
    with monkeypatch.context() as writes:
        writes.setattr(scenario.database, "session", reject_writes)
        report = await _review(scenario).inspect(EDITOR, command)

    assert report.active_revision_id == original.revision_id
    assert report.candidate_revision_id == command.candidate_revision_id
    assert report.comparison.no_static_blockers
    assert checked_sources == [BASELINE_SOURCE, CANDIDATE_SOURCE]
    assert scenario.runtime.prepared == scenario.runtime.checked == []
    assert await scenario.store.read_snapshot(command.connector_id) == before
    assert not await stream.list_after(checkpoint, 20)
    assert isinstance((await scenario.drafts.read_draft(EDITOR, original.draft_id)).metadata.validation, NoDraftValidation)


@pytest.mark.parametrize("condition", ["stale", "foreign"])
async def test_inspect_rejects_stale_or_foreign_pair_before_validation(
    scenario: RevisionApplyScenario, condition: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    if condition == "stale":
        command = replace(command, expected_active_revision_id=uuid4())
        expected = RevisionApplyErrorCode.STALE
    else:
        other = await scenario.drafts.create(EDITOR, "foreign source")
        command = replace(command, candidate_revision_id=other.revision_id)
        expected = RevisionApplyErrorCode.CANDIDATE_NOT_FOUND

    async def reject_validation(source: str) -> ValidationOutcome:
        pytest.fail("a stale or foreign pair must not reach validation")

    monkeypatch.setattr(scenario.runtime, "validate", reject_validation)
    with pytest.raises(RevisionApplyError) as failure:
        await _review(scenario).inspect(EDITOR, command)

    assert failure.value.code == expected


async def _set_ask(scenario: RevisionApplyScenario, connector_id: str) -> None:
    policies = DatabaseConnectorInvocationPolicyStore(scenario.database)
    await policies.compare_and_set_batch((ConnectorInvocationPolicyUpdate(
        ConnectorInvocationPolicyKey("portable", connector_id, "disabled"), "ask", 0,
    ),))


async def test_review_snapshot_reads_all_tool_policies_in_the_snapshot_session(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    await _set_ask(scenario, portable_permission_id(command.connector_id))
    open_session = scenario.database.read_session
    session_count = 0

    @asynccontextmanager
    async def count_sessions() -> AsyncIterator[ReadSession]:
        nonlocal session_count
        session_count += 1
        async with open_session() as session:
            yield session

    monkeypatch.setattr(scenario.database, "read_session", count_sessions)
    snapshot = await DatabaseRevisionReviewStore(scenario.database).read_review_snapshot(command.connector_id)

    assert session_count == 1
    assert [policy.key.operation_name for policy in snapshot.policies] == ["disabled", "greet"]
    assert snapshot.policies[0].mode == "ask"


async def test_inspect_reports_ask_policy_even_for_a_disabled_unchanged_tool(scenario: RevisionApplyScenario) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    await _set_ask(scenario, portable_permission_id(command.connector_id))

    report = await _review(scenario).inspect(EDITOR, command)

    assert report.comparison.no_static_blockers
    assert report.ask_operation_names == ("disabled",)


@pytest.mark.parametrize("input_schema,blockers", [
    ({"type": "object"}, ()),
    ({"type": "object", "allOf": [{"maxProperties": 1}]}, (ToolPolicyBlocker("new_tool", "unsupported_input_schema"),)),
])
async def test_inspect_validates_added_tool_without_blocking_its_addition(
    scenario: RevisionApplyScenario, input_schema: dict[str, object], blockers: tuple[ToolPolicyBlocker, ...],
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    manifest = scenario.runtime.manifests[BASELINE_SOURCE]
    added = manifest.tools[0].model_copy(update={"operation_name": "new_tool", "input_schema": input_schema})
    scenario.runtime.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update={"tools": (*manifest.tools, added)})

    report = await _review(scenario).inspect(EDITOR, command)

    assert report.comparison.tools.added == (added,)
    assert report.comparison.blockers == blockers


@pytest.mark.parametrize("condition", ["operation", "schema", "configuration", "implementation"])
async def test_inspect_reports_static_blockers_without_discarding_diff(scenario: RevisionApplyScenario, condition: str) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    manifest = scenario.runtime.manifests[CANDIDATE_SOURCE]
    greet, disabled = manifest.tools
    match condition:
        case "operation":
            manifest = manifest.model_copy(update={"tools": (greet.model_copy(update={"operation_name": "renamed"}), disabled)})
        case "schema":
            manifest = manifest.model_copy(update={"tools": (greet.model_copy(update={"input_schema": {"$ref": "#/other"}}), disabled)})
        case "configuration":
            schema = loads(manifest.configuration_schema_json)
            schema["required"].append("language")
            manifest = manifest.model_copy(update={"configuration_schema_json": json_snapshot(schema)})
        case "implementation":
            manifest = scenario.runtime.manifests[BASELINE_SOURCE]
    scenario.runtime.manifests[CANDIDATE_SOURCE] = manifest

    report = await _review(scenario).inspect(EDITOR, command)

    match condition:
        case "operation":
            assert report.comparison.blockers == ("operation_set_changed",)
            assert [tool.operation_name for tool in report.comparison.tools.added] == ["renamed"]
            assert [tool.operation_name for tool in report.comparison.tools.removed] == ["greet"]
        case "schema":
            assert report.comparison.blockers == (ToolPolicyBlocker("greet", "unsupported_input_schema"),)
            assert report.comparison.tools.changed[0].fields == ("description", "input_schema", "output_schema")
        case "configuration":
            assert report.comparison.blockers == ("saved_configuration_rejected",)
            assert report.comparison.configuration.saved_configuration == "rejected"
        case "implementation":
            assert report.comparison.no_static_blockers
            assert not report.comparison.tools.client_compatibility_risk
            assert report.comparison.configuration.saved_configuration == "not_required"


@pytest.mark.parametrize("race", ["configuration", "policy", "publication", "head"])
async def test_inspect_rechecks_mutable_snapshot_but_not_head_after_validation(
    scenario: RevisionApplyScenario, race: Literal["configuration", "policy", "publication", "head"],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    validate = scenario.runtime.validate

    async def concurrent_commit(source: str) -> ValidationOutcome:
        if source == CANDIDATE_SOURCE:
            scoped_id = portable_permission_id(command.connector_id)
            match race:
                case "configuration":
                    await scenario.catalog.replace_configuration(command.connector_id, SAVED_VALUES)
                    await mark_configuration_ready(scenario.readiness, command.connector_id)
                case "policy":
                    await _set_ask(scenario, scoped_id)
                case "publication":
                    publishing = await create_connector_publishing_store(scenario.database)
                    await publishing.unpublish_connector(scoped_id)
                    await publishing.publish_connector(scoped_id)
                case "head":
                    revised = await scenario.drafts.save_revision(EDITOR, original.draft_id, command.candidate_revision_id, "new head")
                    assert isinstance(revised, DraftReceipt)
        return await validate(source)

    monkeypatch.setattr(scenario.runtime, "validate", concurrent_commit)
    if race == "head":
        report = await _review(scenario).inspect(EDITOR, command)
        assert report.candidate_revision_id == command.candidate_revision_id
    else:
        with pytest.raises(RevisionApplyError) as failure:
            await _review(scenario).inspect(EDITOR, command)
        assert failure.value.code == RevisionApplyErrorCode.STATE_CHANGED
