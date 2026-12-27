from asyncio import CancelledError
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from json import loads
from typing import Literal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr

from tests.support.sdk_configuration import begin_saved_check, put_binding, remove_saved_binding, rotate_binding, save_settings
from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.sdk_revision_application import (
    AUTHOR,
    BASELINE_SOURCE,
    CANDIDATE_SOURCE,
    EDITOR,
    SAVED_VALUES,
    RevisionApplyScenario,
    RevisionTestRuntime,
    mixed_revision, prepare_apply_scenario,
)
from umbod.core.connectors.sdk.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.sdk.contracts import PreparedSdkConnector
from umbod.core.connectors.sdk.draft_validation import ValidationOutcome
from umbod.core.connectors.sdk.draft_validation.models import ValidatedPromptSnapshot
from umbod.core.connectors.sdk.drafts import DraftReceipt, NoDraftValidation
from umbod.core.connectors.sdk.drafts.schema import (
    DRAFT_TABLE, REVISION_TABLE, SHARED_DRAFT_ID, SHARED_DRAFT_TABLE, DraftKey, DraftRow, RevisionKey, RevisionRow,
)
from umbod.core.connectors.sdk.managed.http_authentication import (
    BearerSdkHttp, HeaderTokenSdkHttp, OAuth2SdkHttp, SdkHttpAuthenticationKey,
    SdkHttpAuthenticationMetadata, SdkHttpAuthenticationSnapshot, VersionedSdkHttpAuthentication,
)
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader, EffectiveSdkPin
from umbod.core.connectors.sdk.managed.readiness import prepare_sdk_bundle
from umbod.core.connectors.sdk.managed.revision_application import RevisionApplyError, RevisionApplyErrorCode, RevisionApplySnapshot
from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision, RevisionDependencies, OperationChange, OperationRequest
from umbod.core.connectors.sdk.managed.http_revision_store import HttpRevisionStrategy
from umbod.core.connectors.sdk.managed.revision_application_store import DatabaseRevisionReviewStore
from umbod.core.connectors.sdk.managed.revision_comparison import ToolPolicyBlocker
from umbod.core.connectors.sdk.managed.revision_inspection import CheckedRevisionPair, SdkRevisionInspection
from umbod.core.connectors.sdk.managed.http_revision_store import HttpRevisionEvidence
from umbod.core.connectors.sdk.managed.configuration_schema import inactive_connector_snapshot
from umbod.core.connectors.sdk.managed.revision_strategy import RevisionContext
from umbod.core.connectors.sdk.managed.revision_review import (
    CandidateAvailability, SdkRevisionReview, SdkRevisionStatus, RevisionDisposition, RevisionReviewSnapshot,
)
from umbod.core.connectors.sdk.managed.schema import (
    MANAGED_ACTIVE_REVISION_TABLE, MANAGED_READINESS_TABLE, ManagedActiveRevision, ManagedActiveRevisionKey,
    ManagedReadinessKey, ManagedReadinessRow,
)
from umbod.core.connectors.sdk.validation import json_snapshot
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyUpdate
from umbod.core.invocation.policy_store import (
    CONNECTOR_INVOCATION_POLICY_TABLE, ConnectorInvocationPolicyRow, ConnectorInvocationPolicyRowKey,
    DatabaseConnectorInvocationPolicyStore,
)
from umbod.core.messaging import DatabaseEventStream
from umbod.core.system_settings.models import UpdateSdkConnectorSettings
from umbod.core.system_settings.store import DatabaseSystemSettingsStore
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


def _review(scenario: RevisionApplyScenario) -> SdkRevisionReview[ApplySdkRevision, RevisionDependencies]:
    return SdkRevisionReview(
        DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http)), SdkRevisionInspection(scenario.drafts, scenario.validation), _enabled,
    )


def _declare_http(scenario: RevisionApplyScenario, source: str, *, raw: bool) -> None:
    scenario.runtime.manifests[source] = scenario.runtime.manifests[source].model_copy(update={
        "http_targets": {"tracker": "Read issues"},
        "http_operations": {} if raw else {"lookup": {
            "target": "tracker", "method": "GET", "path": ["issues"],
            "headers": {"X-API-Key": {"source": "token"}},
        }},
    })


async def test_http_review_id_preserves_serialized_evidence_vector(scenario: RevisionApplyScenario) -> None:
    _declare_http(scenario, BASELINE_SOURCE, raw=True)
    _declare_http(scenario, CANDIDATE_SOURCE, raw=False)
    _, original, command = await prepare_apply_scenario(scenario)
    checked = await SdkRevisionInspection(scenario.drafts, scenario.validation).check_exact_pair(
        AUTHOR, original.draft_id, original.revision_id, command.candidate_revision_id,
    )
    assert isinstance(checked, CheckedRevisionPair)
    baseline = DraftReceipt(UUID(int=1), UUID(int=2), "a" * 64)
    candidate = DraftReceipt(UUID(int=1), UUID(int=3), "b" * 64)
    pair = CheckedRevisionPair(
        replace(checked.baseline, revision=replace(checked.baseline.revision, receipt=baseline)),
        replace(checked.candidate, revision=replace(checked.candidate.revision, receipt=candidate)),
        "profile-1",
    )
    targets = inactive_connector_snapshot(pair.candidate.manifest).targets
    previous = SdkHttpAuthenticationSnapshot(
        EffectiveSdkPin(baseline, pair.profile_id),
        inactive_connector_snapshot(pair.baseline.manifest).targets.for_kind(HTTP_INVENTORY).declarations,
        {"tracker": VersionedSdkHttpAuthentication(
            SdkHttpAuthenticationMetadata(origin="https://example.com", authentication_type="bearer"), UUID(int=4), True,
        )},
    )
    evidence = HttpRevisionEvidence(scenario.http, previous, {"tracker": "generation-1"})
    plan = evidence.plan(RevisionContext(pair, targets, UUID(int=5), UUID(int=6), 7))
    assert plan.review_id == "0664e2fe8f32dd702b0b9c46541e47cc1af7005012697ff73abbe35f78212548"
    altered = replace(pair, candidate=replace(pair.candidate, manifest=mixed_revision(pair.candidate.manifest)))
    altered_plan = evidence.plan(RevisionContext(altered, targets, UUID(int=5), UUID(int=6), 7))
    assert altered_plan.review_id != plan.review_id
    unavailable = replace(previous, configured={"tracker": replace(previous.configured["tracker"], available=False)})
    changed = replace(evidence, previous=unavailable).plan(RevisionContext(pair, targets, UUID(int=5), UUID(int=6), 7))
    assert changed.review_id != plan.review_id
    assert isinstance(changed.review, RevisionDependencies)
    target, = changed.review.targets
    assert target.binding_exists and target.action == "configure"
    assert target.origin is None and target.authentication_type is None


@pytest.mark.parametrize("new_scope", [True, False])
async def test_oauth_revision_reconciles_required_scopes_without_exposing_credentials(
    scenario: RevisionApplyScenario, new_scope: bool,
) -> None:
    required = ["issues.write"] if new_scope else ["issues.read"]
    for source, requirement in (
        (BASELINE_SOURCE, {"authentication": "bearer"}),
        (CANDIDATE_SOURCE, {"authentication": "oauth2", "scopes": required}),
    ):
        scenario.runtime.manifests[source] = scenario.runtime.manifests[source].model_copy(update={
            "http_targets": {"tracker": {"description": "Issues", **requirement}},
        })
    _, original, command = await prepare_apply_scenario(scenario)
    key = SdkHttpAuthenticationKey(command.connector_id, original.revision_id, "tracker")
    credentials = OAuth2SdkHttp(
        origin="https://issues.example", authentication_type="oauth2", token_endpoint="https://login.example/token",
        client_id="private-client", client_secret=SecretStr("previous-secret"), scopes=["issues.read"],
    )
    await put_binding(scenario.database, scenario.http, key, credentials)
    events = await DatabaseEventStream(scenario.database).list_after(0, 20)
    assert events[-1].event.metadata["http_provider.tracker"] == "oauth2"
    assert all(value not in repr(events) for value in ("private-client", "previous-secret", "login.example"))
    previous = (await scenario.http.read(command.connector_id)).configured["tracker"]
    plan = (await _review(scenario).inspect(EDITOR, command)).dependencies
    assert isinstance(plan, RevisionDependencies)
    target, = plan.targets
    assert target.action == ("configure" if new_scope else "retain")
    assert target.token_endpoint == credentials.token_endpoint and target.approved_scopes == credentials.scopes
    assert target.scopes == required and target.authentication == "oauth2"
    assert "private-client" not in repr(plan) and "previous-secret" not in repr(plan)
    reviewed = replace(command, review_id=plan.review_id)
    if new_scope:
        with pytest.raises(RevisionApplyError) as failure:
            await scenario.application.apply(EDITOR, replace(reviewed, http_authentication={"tracker": credentials}))
        assert failure.value.code == RevisionApplyErrorCode.INCOMPATIBLE
        credentials = credentials.model_copy(update={"scopes": required, "client_secret": SecretStr("new-secret")})
        reviewed = replace(reviewed, http_authentication={"tracker": credentials})
    await scenario.application.apply(EDITOR, reviewed)
    current = await scenario.http.read(command.connector_id)
    assert current.ready and current.active_revision_id == command.candidate_revision_id
    version = current.configured["tracker"].version
    assert version != previous.version
    assert await scenario.http.oauth2_for(replace(key, expected_active_revision_id=current.active_revision_id), version) == credentials


async def test_review_and_apply_named_to_raw_requires_explicit_new_binding(scenario: RevisionApplyScenario) -> None:
    _declare_http(scenario, BASELINE_SOURCE, raw=False)
    _declare_http(scenario, CANDIDATE_SOURCE, raw=True)
    _, original, command = await prepare_apply_scenario(scenario)
    key = SdkHttpAuthenticationKey(command.connector_id, original.revision_id, "tracker")
    await put_binding(scenario.database, scenario.http, key, HeaderTokenSdkHttp(
        origin="https://issues.example", authentication_type="header_token", header_tokens={"default": SecretStr("previous")},
    ))
    report = await _review(scenario).inspect(EDITOR, command)
    plan = report.dependencies
    assert isinstance(plan, RevisionDependencies) and plan.raw_http
    assert plan.operations == (OperationChange("lookup", OperationRequest("GET", "tracker", "/issues"), None, ()),)
    assert plan.targets[0].action == "configure" and not plan.targets[0].token_headers
    reviewed = replace(command, review_id=plan.review_id)
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, reviewed)
    assert failure.value.code == RevisionApplyErrorCode.INCOMPATIBLE
    assert (await scenario.http.read(command.connector_id)).active_revision_id == original.revision_id
    replacement = BearerSdkHttp(
        origin="https://new.example", authentication_type="bearer", bearer_token=SecretStr("replacement"),
    )
    await scenario.application.apply(EDITOR, replace(reviewed, http_authentication={"tracker": replacement}))
    active = await scenario.http.read(command.connector_id)
    assert active.ready and active.active_revision_id == command.candidate_revision_id
    assert active.configured["tracker"].authentication.origin == replacement.origin
    assert await scenario.http.bearer_token_for(
        SdkHttpAuthenticationKey(command.connector_id, active.active_revision_id, "tracker"), active.configured["tracker"].version,
    ) == replacement.bearer_token


@pytest.mark.parametrize("remove", [True, False])
async def test_reconcile_named_dependencies_atomically(scenario: RevisionApplyScenario, remove: bool) -> None:
    _declare_http(scenario, BASELINE_SOURCE, raw=False)
    if not remove:
        _declare_http(scenario, CANDIDATE_SOURCE, raw=False)
    _, original, command = await prepare_apply_scenario(scenario)
    key = SdkHttpAuthenticationKey(command.connector_id, original.revision_id, "tracker")
    authentication = HeaderTokenSdkHttp(
        origin="https://issues.example", authentication_type="header_token", header_tokens={"default": SecretStr("stored-token")},
    )
    await put_binding(scenario.database, scenario.http, key, authentication)
    before = await scenario.http.read(command.connector_id)
    report = await _review(scenario).inspect(EDITOR, command)
    assert "stored-token" not in repr(report)
    plan = report.dependencies
    assert isinstance(plan, RevisionDependencies)
    assert plan.targets[0].action == ("remove" if remove else "retain")
    assert not plan.raw_http
    stream = DatabaseEventStream(scenario.database)
    checkpoint = (await stream.list_after(0, 20))[-1].sequence
    await scenario.application.apply(EDITOR, replace(command, review_id=plan.review_id))
    assert len(await stream.list_after(checkpoint, 20)) == 1
    active = await scenario.http.read(command.connector_id)
    assert active.ready and active.active_revision_id == command.candidate_revision_id
    bundle = await DatabasePinnedSdkSourceReader(scenario.database).read_pinned_bundle(command.connector_id)
    assert (await prepare_sdk_bundle(scenario.runtime, bundle)).source == CANDIDATE_SOURCE
    if remove:
        assert not active.targets and not active.configured
        http = bundle.targets.for_kind(HTTP_INVENTORY)
        assert not http.declarations and not http.operations_digest
    else:
        assert active.configured["tracker"].version != before.configured["tracker"].version
        tracker, = bundle.targets.for_kind(HTTP_INVENTORY).declarations
        assert tracker.target_id == "tracker" and tracker.token_headers == {"default": "X-API-Key"}
        assert await scenario.http.header_tokens_for(
            SdkHttpAuthenticationKey(command.connector_id, active.active_revision_id, "tracker"),
            active.configured["tracker"].version, active.targets[0].token_headers,
        ) == authentication.header_tokens


async def test_runtime_cannot_drop_reviewed_operation_restrictions(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare_http(scenario, CANDIDATE_SOURCE, raw=False)
    _, original, command = await prepare_apply_scenario(scenario)
    plan = (await _review(scenario).inspect(EDITOR, command)).dependencies
    assert isinstance(plan, RevisionDependencies)
    prepare = scenario.runtime.prepare

    async def prepare_raw(source: str) -> PreparedSdkConnector:
        prepared = await prepare(source)
        manifest = prepared.manifest
        del manifest["http_operations"]
        return PreparedSdkConnector(source, bytes.fromhex(prepared.source_sha256), json_snapshot(manifest))

    monkeypatch.setattr(scenario.runtime, "prepare", prepare_raw)
    authentication = HeaderTokenSdkHttp(
        origin="https://issues.example", authentication_type="header_token", header_tokens={"default": SecretStr("new-token")},
    )
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, replace(command, review_id=plan.review_id, http_authentication={"tracker": authentication}))
    assert failure.value.code == RevisionApplyErrorCode.INVALID
    assert not scenario.runtime.checked
    current = await scenario.http.read(command.connector_id)
    assert current.active_revision_id == original.revision_id and not current.targets


@pytest.mark.parametrize("during_validation", [True, False])
async def test_rotation_invalidates_dependency_review(scenario: RevisionApplyScenario, during_validation: bool) -> None:
    for source in (BASELINE_SOURCE, CANDIDATE_SOURCE):
        _declare_http(scenario, source, raw=True)
    _, original, command = await prepare_apply_scenario(scenario)
    key = SdkHttpAuthenticationKey(command.connector_id, original.revision_id, "tracker")
    authentication = BearerSdkHttp(
        origin="https://issues.example", authentication_type="bearer", bearer_token=SecretStr("first"),
    )
    await put_binding(scenario.database, scenario.http, key, authentication)
    plan = (await _review(scenario).inspect(EDITOR, command)).dependencies
    assert isinstance(plan, RevisionDependencies)

    async def rotate() -> None:
        await rotate_binding(scenario.database, scenario.http, key, authentication.model_copy(update={"bearer_token": SecretStr("second")}))

    if during_validation:
        scenario.runtime.after_check = rotate
    else:
        await rotate()
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, replace(command, review_id=plan.review_id))
    assert failure.value.code == RevisionApplyErrorCode.STATE_CHANGED
    current = await scenario.http.read(command.connector_id)
    assert current.active_revision_id == original.revision_id
    assert await scenario.http.bearer_token_for(key, current.configured["tracker"].version) == SecretStr("second")


async def test_disabling_authoring_during_validation_prevents_switch(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)

    async def disable() -> None:
        await DatabaseSystemSettingsStore(scenario.database).update(UpdateSdkConnectorSettings(sdk_connectors_enabled=False))

    scenario.runtime.after_check = disable
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)
    assert failure.value.code == RevisionApplyErrorCode.DRAFTS_DISABLED
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision == original


@pytest.mark.parametrize("during_validation", [True, False])
async def test_configure_then_revoke_invalidates_missing_binding_review(
    scenario: RevisionApplyScenario, during_validation: bool,
) -> None:
    for source in (BASELINE_SOURCE, CANDIDATE_SOURCE):
        _declare_http(scenario, source, raw=True)
    _, original, command = await prepare_apply_scenario(scenario)
    plan = (await _review(scenario).inspect(EDITOR, command)).dependencies
    assert isinstance(plan, RevisionDependencies) and plan.targets[0].action == "configure"
    key = SdkHttpAuthenticationKey(command.connector_id, original.revision_id, "tracker")
    binding = BearerSdkHttp(origin="https://issues.example", authentication_type="bearer", bearer_token=SecretStr("temporary"))

    async def revoke() -> None:
        await put_binding(scenario.database, scenario.http, key, binding)
        version = (await scenario.http.read(key.connector_id)).configured[key.target_id].version
        await remove_saved_binding(scenario.database, key, version)

    if during_validation:
        scenario.runtime.after_check = revoke
    else:
        await revoke()
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, replace(command, review_id=plan.review_id, http_authentication={"tracker": binding}))
    assert failure.value.code == RevisionApplyErrorCode.STATE_CHANGED
    current = await scenario.http.read(command.connector_id)
    assert current.active_revision_id == original.revision_id and not current.configured


async def test_status_uses_one_read_session(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    store = DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http))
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

    assert status == SdkRevisionStatus(command.expected_active_revision_id, command.candidate_revision_id, True, True)
    assert session_count == 1


@pytest.mark.parametrize("condition", ["private", "already_active"])
async def test_status_requires_a_shared_pin(scenario: RevisionApplyScenario, condition: str) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    store = DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http))
    if condition == "private":
        async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(SHARED_DRAFT_TABLE, DeleteQuery(Equals(SHARED_DRAFT_ID, str(original.draft_id))))
        with pytest.raises(RevisionApplyError) as failure:
            await store.read_status(command.connector_id, authoring_enabled=True)
        assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE
        return

    await scenario.application.apply(EDITOR, command)
    result = await store.read_status(command.connector_id, authoring_enabled=True)
    assert result == SdkRevisionStatus(command.candidate_revision_id, CandidateAvailability.NO_CANDIDATE, True, True)


async def test_status_distinguishes_a_malformed_head_from_no_candidate(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    key = DraftKey(draft_id=str(original.draft_id))
    broken = DraftRow(draft_id=key.draft_id, issuer=AUTHOR.author.issuer, subject=AUTHOR.author.subject, head_revision_id="broken")
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(DRAFT_TABLE, UpsertCommand(key=key, row=broken))

    store = DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http))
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
        await DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http)).read_status(command.connector_id, authoring_enabled=True)

    assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE
    assert failure.value.__context__ is None


type RevisionRead = Literal["status", "review", "apply"]


async def _read_revision(
    scenario: RevisionApplyScenario, operation: RevisionRead, connector_id: UUID,
) -> SdkRevisionStatus | RevisionReviewSnapshot[ApplySdkRevision, RevisionDependencies] | RevisionApplySnapshot[ApplySdkRevision, RevisionDependencies]:
    review = DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http))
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
        await begin_saved_check(scenario.database, connector_id)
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


@pytest.mark.parametrize("removed", ["prompt", "resource", "resource_template"])
async def test_removed_read_identity_blocks_switch_even_when_disabled(
    scenario: RevisionApplyScenario, removed: str,
) -> None:
    baseline = mixed_revision(scenario.runtime.manifests[BASELINE_SOURCE])
    scenario.runtime.manifests[BASELINE_SOURCE] = baseline
    _, original, command = await prepare_apply_scenario(scenario)
    if removed == "prompt":
        candidate = baseline.model_copy(update={"prompts": ()})
    else:
        resource = baseline.resources[0 if removed == "resource" else 1]
        replacement = resource.model_copy(update={"uri_template": resource.uri_template.replace("library", "books")})
        candidate = baseline.model_copy(update={
            "resources": tuple(replacement if item == resource else item for item in baseline.resources),
        })
    scenario.runtime.manifests[CANDIDATE_SOURCE] = candidate

    report = await _review(scenario).inspect(EDITOR, command)

    assert report.comparison.blockers == ("operation_set_changed",)
    if removed == "prompt":
        assert report.comparison.prompts.removed == baseline.prompts
    else:
        assert report.comparison.resources.removed == (resource,)
        assert report.comparison.resources.added == (replacement,)
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)
    assert failure.value.code == RevisionApplyErrorCode.INCOMPATIBLE
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision == original
    assert not scenario.runtime.prepared


async def test_tool_less_switch_compares_retained_prompt_and_resource_contracts(scenario: RevisionApplyScenario) -> None:
    mixed = mixed_revision(scenario.runtime.manifests[BASELINE_SOURCE])
    baseline = mixed.model_copy(update={"tools": ()})
    scenario.runtime.manifests[BASELINE_SOURCE] = baseline
    prompt = baseline.prompts[0].model_copy(update={"description": "Revised greeting"})
    resource = baseline.resources[0].model_copy(update={"name": "library", "handler_id": "resource:library"})
    candidate = baseline.model_copy(update={"prompts": (prompt,), "resources": (resource, baseline.resources[1])})
    scenario.runtime.manifests[CANDIDATE_SOURCE] = candidate
    _, _, command = await prepare_apply_scenario(scenario)

    report = await _review(scenario).inspect(EDITOR, command)

    assert report.disposition == RevisionDisposition.DIRECT
    assert report.comparison.resources.changed[0].fields == ("name", "handler_id")
    assert report.comparison.prompts.changed[0].fields == ("description",)
    assert report.comparison.prompts.changed[0].before == baseline.prompts[0]
    assert report.comparison.prompts.changed[0].after == prompt
    await scenario.application.apply(EDITOR, command)
    active = await scenario.store.read_snapshot(command.connector_id)
    assert active.catalog.capabilities.resources == candidate.resources
    assert active.catalog.capabilities.prompts == candidate.prompts
    assert not active.catalog.capabilities.tools


async def test_review_and_apply_reject_changed_baseline_before_runtime_or_catalog_changes(
    scenario: RevisionApplyScenario, prompt: ValidatedPromptSnapshot,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    before = await scenario.store.read_snapshot(command.connector_id)
    scenario.runtime.manifests[BASELINE_SOURCE] = scenario.runtime.manifests[BASELINE_SOURCE].model_copy(
        update={"manifest_version": 3, "prompts": (prompt,)},
    )

    with pytest.raises(RevisionApplyError) as review:
        await _review(scenario).inspect(EDITOR, command)
    with pytest.raises(RevisionApplyError) as apply:
        await scenario.application.apply(EDITOR, command)

    assert review.value.code == apply.value.code == RevisionApplyErrorCode.UNAVAILABLE
    assert scenario.runtime.prepared == []
    assert await scenario.store.read_snapshot(command.connector_id) == before


async def test_review_and_apply_do_not_treat_a_corrupt_policy_as_direct(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    key = ConnectorInvocationPolicyRowKey(
        connector_kind="sdk", connector_id=sdk_permission_id(command.connector_id), operation_name="greet",
    )
    row = ConnectorInvocationPolicyRow(**key.model_dump(), mode="broken", revision=1)
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(CONNECTOR_INVOCATION_POLICY_TABLE, UpsertCommand(key=key, row=row))

    with pytest.raises(RevisionApplyError) as review_failure:
        await DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http)).read_review_snapshot(command.connector_id)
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

    review = DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http))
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
        ConnectorInvocationPolicyKey("sdk", connector_id, "disabled"), "ask", 0,
    ),))


async def test_review_snapshot_reads_all_tool_policies_in_the_snapshot_session(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    await _set_ask(scenario, sdk_permission_id(command.connector_id))
    open_session = scenario.database.read_session
    session_count = 0

    @asynccontextmanager
    async def count_sessions() -> AsyncIterator[ReadSession]:
        nonlocal session_count
        session_count += 1
        async with open_session() as session:
            yield session

    monkeypatch.setattr(scenario.database, "read_session", count_sessions)
    snapshot = await DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http)).read_review_snapshot(command.connector_id)

    assert session_count == 1
    assert [policy.key.operation_name for policy in snapshot.policies] == ["disabled", "greet"]
    assert snapshot.policies[0].mode == "ask"


async def test_inspect_reports_ask_policy_even_for_a_disabled_unchanged_tool(scenario: RevisionApplyScenario) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    await _set_ask(scenario, sdk_permission_id(command.connector_id))

    report = await _review(scenario).inspect(EDITOR, command)

    assert report.comparison.no_static_blockers
    assert report.ask_operation_names == ("disabled",)
    assert report.disposition == RevisionDisposition.BLOCKED


@pytest.mark.parametrize("input_schema,blockers", [
    ({"type": "object"}, ()),
    ({"type": "object", "allOf": [{"maxProperties": 1}]}, ("unsupported_candidate_manifest", ToolPolicyBlocker("new_tool", "unsupported_input_schema"))),
])
async def test_inspect_validates_added_tool_without_blocking_its_addition(
    scenario: RevisionApplyScenario, input_schema: dict[str, object], blockers: tuple[str | ToolPolicyBlocker, ...],
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    manifest = scenario.runtime.manifests[BASELINE_SOURCE]
    added = manifest.tools[0].model_copy(update={"operation_name": "new_tool", "handler_id": "tool:new_tool", "input_schema": input_schema})
    scenario.runtime.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update={"tools": (*manifest.tools, added)})

    report = await _review(scenario).inspect(EDITOR, command)

    assert report.comparison.tools.added == (added,)
    assert report.comparison.blockers == blockers
    assert report.disposition == (RevisionDisposition.BLOCKED if blockers else RevisionDisposition.DIRECT)


@pytest.mark.parametrize("condition", ["operation", "schema", "configuration", "implementation"])
async def test_inspect_reports_static_blockers_without_discarding_diff(scenario: RevisionApplyScenario, condition: str) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    manifest = scenario.runtime.manifests[CANDIDATE_SOURCE]
    greet, disabled = manifest.tools
    match condition:
        case "operation":
            manifest = manifest.model_copy(update={"tools": (greet.model_copy(update={"operation_name": "renamed", "handler_id": "tool:renamed"}), disabled)})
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
            assert report.comparison.blockers == ("unsupported_candidate_manifest", ToolPolicyBlocker("greet", "unsupported_input_schema"))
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
            scoped_id = sdk_permission_id(command.connector_id)
            match race:
                case "configuration":
                    await save_settings(scenario.database, command.connector_id, {"workspace": "intervening"})
                    await save_settings(scenario.database, command.connector_id, SAVED_VALUES)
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
