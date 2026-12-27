from asyncio import CancelledError, Event, create_task, gather, wait_for
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from hashlib import sha256
from json import loads
from typing import Literal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.support.sdk_configuration import allow_commit, begin_saved_check, save_settings, valid_settings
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
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.connectors.sdk.contracts import PreparedSdkConnector
from umbod.core.connectors.sdk.draft_validation import DraftValidationUnavailable, ValidationChecks, ValidationOutcome
from umbod.core.connectors.sdk.drafts import DraftReceipt
from umbod.core.connectors.sdk.drafts.schema import SHARED_DRAFT_ID, SHARED_DRAFT_TABLE
from umbod.core.connectors.sdk.managed.catalog import SdkConnectorCatalog
from umbod.core.connectors.sdk.managed.catalog_models import ConfigurationFieldRejection, ManagedConnectorConfiguration, SavedConfiguration, StaleConfiguration
from umbod.core.connectors.sdk.managed.configuration import (
    apply_reviewed_configuration_in_session, prepare_configuration_in_session, validate_candidate,
)
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.managed.evidence import inventory_row
from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.pinned_source import (
    DatabasePinnedSdkSourceReader, PinnedSdkSource, PinnedSdkSourceUnavailable, read_managed_connector,
)
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable
from umbod.core.connectors.sdk.managed.readiness_ports import SdkReadinessMissing
from umbod.core.connectors.sdk.managed.revision_application import AppliedSdkRevision, RevisionApplyError, RevisionApplyErrorCode
from umbod.core.connectors.sdk.managed.runtime_projection import DatabaseSdkProjection
from umbod.core.connectors.sdk.managed.schema import MANAGED_INVENTORY_CONNECTOR_ID, MANAGED_INVENTORY_TABLE, ManagedInventoryKey
from umbod.core.connectors.sdk.ports import SdkExecutionError
from umbod.core.connectors.sdk.source import encode_source, make_source
from umbod.core.connectors.sdk.validation import json_snapshot
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyUpdate
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore
from umbod.core.messaging import DatabaseEventStream
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.persistence import Database, DatabaseSession, DeleteQuery, Equals, PersistenceOperationError, TransactionMode, UpsertCommand
from umbod.core.publishing.factories import create_connector_publishing_store

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def scenario() -> AsyncIterator[RevisionApplyScenario]:
    persistence = await prepared_inmemory_runtime()
    try:
        yield RevisionApplyScenario(persistence.database, RevisionTestRuntime())
    finally:
        await persistence.shutdown()


async def test_configuration_write_cannot_mark_changed_source_ready(
    scenario: RevisionApplyScenario, replace_source_bytes: Callable[[Database, DraftReceipt, str], Awaitable[None]],
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    before = await scenario.catalog.read_configuration(command.connector_id)
    await replace_source_bytes(scenario.database, original, "unreviewed source")

    with pytest.raises(ManagedCatalogUnavailable):
        await save_settings(scenario.database, command.connector_id, {"workspace": "reviewed"})
    with pytest.raises(ManagedCatalogUnavailable):
        await scenario.catalog.read_configuration(command.connector_id)
    assert not await scenario.readiness.is_ready(command.connector_id)
    await replace_source_bytes(scenario.database, original, BASELINE_SOURCE)
    assert await scenario.catalog.read_configuration(command.connector_id) == before


async def test_readiness_does_not_authorize_source_changed_after_configuration_check_began(
    scenario: RevisionApplyScenario, replace_source_bytes: Callable[[Database, DraftReceipt, str], Awaitable[None]],
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    connector_id = command.connector_id
    before = await scenario.store.read_snapshot(connector_id)
    checking = await begin_saved_check(scenario.database, connector_id)
    await replace_source_bytes(scenario.database, original, encode_source(make_source(BASELINE_SOURCE, {"message.txt": "extra"})))

    assert not await scenario.readiness.record_ready(connector_id, checking.generation)
    assert await scenario.readiness.read_status(connector_id) == "unchecked"
    assert await scenario.readiness.begin_configuration_check(connector_id, before.active_pin) is SdkReadinessMissing.NOT_READY


async def test_switch_rechecks_candidate_bytes_after_runtime_preparation(
    scenario: RevisionApplyScenario, replace_source_bytes: Callable[[Database, DraftReceipt, str], Awaitable[None]],
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    candidate = await scenario.drafts.read_revision(EDITOR, original.draft_id, command.candidate_revision_id)

    async def change_candidate() -> None:
        altered = make_source(CANDIDATE_SOURCE, {"message.txt": "extra"})
        await replace_source_bytes(scenario.database, candidate.receipt, encode_source(altered))

    scenario.runtime.after_check = change_candidate
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)
    assert failure.value.code == RevisionApplyErrorCode.STATE_CHANGED
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision == original


async def test_stale_preparation_cannot_withdraw_a_new_revisions_readiness(scenario: RevisionApplyScenario) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    original = await scenario.store.read_snapshot(command.connector_id)
    await scenario.application.apply(EDITOR, command)
    current = await scenario.store.read_snapshot(command.connector_id)

    result = await scenario.readiness.begin_configuration_check(command.connector_id, original.active_pin)

    assert result is SdkReadinessMissing.NOT_READY
    assert await scenario.store.read_snapshot(command.connector_id) == current


async def test_exact_non_head_switch_retains_identity_and_original_receipt(scenario: RevisionApplyScenario) -> None:
    receipt, original, command = await prepare_apply_scenario(scenario)
    before = await scenario.store.read_snapshot(command.connector_id)
    assert before.active_pin.revision == original
    revised = await scenario.drafts.save_revision(EDITOR, original.draft_id, command.candidate_revision_id, "later head")
    assert isinstance(revised, DraftReceipt)
    stream = DatabaseEventStream(scenario.database)
    checkpoint = (await stream.list_after(0, 20))[-1].sequence
    reader = DatabasePinnedSdkSourceReader(scenario.database)
    baseline = await reader.read_pinned_bundle(command.connector_id)
    assert baseline.source == PinnedSdkSource(BASELINE_SOURCE, original.source_sha256)

    result = await scenario.application.apply(EDITOR, command)

    assert result == AppliedSdkRevision(command.connector_id, original.revision_id, command.candidate_revision_id)
    current = await scenario.store.read_snapshot(command.connector_id)
    assert current.active_pin.revision.revision_id == command.candidate_revision_id
    assert current.configuration.generation != before.configuration.generation
    assert not await scenario.readiness.record_ready(command.connector_id, before.configuration.generation)
    assert current.configuration.values == SAVED_VALUES
    assert scenario.runtime.checked == [SAVED_VALUES]
    assert scenario.runtime.prepared == [CANDIDATE_SOURCE]
    bundle = await reader.read_pinned_bundle(command.connector_id)
    assert bundle.source == PinnedSdkSource(CANDIDATE_SOURCE, sha256(CANDIDATE_SOURCE.encode()).hexdigest())
    assert bundle.inventory.capabilities.tools[0].input_schema["required"] == ["recipient"]
    configured = await scenario.catalog.read_configuration(command.connector_id)
    assert configured.connector.name == "Candidate"
    assert {field.name for field in configured.fields} == {"workspace", "language"}
    assert await scenario.submission.submit(AUTHOR, original.draft_id, original.revision_id) == receipt
    assert await scenario.store.read_snapshot(command.connector_id) == current
    event, = await stream.list_after(checkpoint, 20)
    expected = connector_discovery_changed_event("sdk", sdk_permission_id(command.connector_id))
    assert event.event.model_dump(exclude={"occurred_at"}) == expected.model_dump(exclude={"occurred_at"})


async def test_switch_adds_tools_to_the_catalog_without_enabling_them(scenario: RevisionApplyScenario) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    manifest = scenario.runtime.manifests[BASELINE_SOURCE]
    added = manifest.tools[0].model_copy(update={"operation_name": "new_tool", "handler_id": "tool:new_tool"})
    scenario.runtime.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update={"tools": (*manifest.tools, added)})
    http = DatabaseSdkHttpAuthenticationStore(scenario.database, AuthenticatedTextCipher(""), bearer_encryption_available=False)
    projection = DatabaseSdkProjection(scenario.database, create_target_readiness(scenario.database, http))

    await scenario.application.apply(EDITOR, command)

    current = await scenario.store.read_snapshot(command.connector_id)
    assert current.active_pin.revision.revision_id == command.candidate_revision_id
    assert {tool.operation_name for tool in current.catalog.capabilities.tools} == {"greet", "disabled", "new_tool"}
    assert {entry.capability.key for entry in await projection.read_capabilities()} == {"greet"}

    activation = await create_capability_activation_store(scenario.database)
    capability = CapabilityRef("sdk", sdk_permission_id(command.connector_id), "tool", "new_tool")
    await activation.set_status(capability, ActivationStatus.ENABLED)
    assert {entry.capability.key for entry in await projection.read_capabilities()} == {"greet", "new_tool"}


async def test_old_profile_can_switch_without_changing_original_submission(scenario: RevisionApplyScenario) -> None:
    scenario.runtime.profile_id = "old-shared-profile"
    receipt, original, command = await prepare_apply_scenario(scenario)
    previous = await scenario.store.read_snapshot(command.connector_id)
    scenario.runtime.profile_id = "current-profile"

    result = await scenario.application.apply(EDITOR, command)

    assert previous.active_pin.profile_id == "old-shared-profile"
    assert result.previous_active_revision_id == original.revision_id
    current = await scenario.store.read_snapshot(command.connector_id)
    assert current.active_pin.profile_id == "current-profile"
    assert current.active_pin.revision.revision_id == command.candidate_revision_id
    async with scenario.database.read_session() as session:
        stored = await read_managed_connector(session, command.connector_id)
    assert (stored.draft_id, stored.revision_id, stored.source_sha256, stored.profile_id) == (
        str(original.draft_id), str(original.revision_id), original.source_sha256, "old-shared-profile",
    )
    assert await scenario.submission.submit(AUTHOR, original.draft_id, original.revision_id) == receipt


@pytest.mark.parametrize("concurrent_change", ["implementation", "same_values"])
async def test_catalog_commit_requires_current_pin_and_write_generation(
    scenario: RevisionApplyScenario, concurrent_change: str,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    original = await scenario.catalog.read_configuration(command.connector_id)
    async with scenario.database.read_session() as session:
        prepared = await prepare_configuration_in_session(
            session, command.connector_id, {"workspace": "stale"}, expected_revision=original.revision,
            expected_active_revision_id=UUID(original.active_revision_id), changes=(),
            targets=create_target_readiness(scenario.database, scenario.http),
        )
    checked = await validate_candidate(prepared, valid_settings)
    if concurrent_change == "implementation":
        scenario.runtime.manifests[CANDIDATE_SOURCE] = scenario.runtime.manifests[BASELINE_SOURCE]
        await scenario.application.apply(EDITOR, command)
    else:
        await save_settings(scenario.database, command.connector_id, {"workspace": "intervening"})
        await save_settings(scenario.database, command.connector_id, SAVED_VALUES)
    current = await scenario.catalog.read_configuration(command.connector_id)
    assert original.configuration == current.configuration
    assert original.fields == current.fields
    with pytest.raises(StaleConfiguration):
        async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)
    assert await scenario.catalog.read_configuration(command.connector_id) == current


async def test_implementation_only_switch_still_emits_one_discovery_event(scenario: RevisionApplyScenario) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    scenario.runtime.manifests[CANDIDATE_SOURCE] = scenario.runtime.manifests[BASELINE_SOURCE]
    stream = DatabaseEventStream(scenario.database)
    checkpoint = (await stream.list_after(0, 20))[-1].sequence

    await scenario.application.apply(EDITOR, command)

    current = await scenario.store.read_snapshot(command.connector_id)
    assert current.active_pin.revision.revision_id == command.candidate_revision_id
    event, = await stream.list_after(checkpoint, 20)
    assert event.event.event_type == "connector.discovery.changed"


async def test_original_retry_does_not_repair_missing_catalog_after_apply(scenario: RevisionApplyScenario) -> None:
    receipt, original, command = await prepare_apply_scenario(scenario)
    await scenario.application.apply(EDITOR, command)
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(
            MANAGED_INVENTORY_TABLE,
            DeleteQuery(Equals(MANAGED_INVENTORY_CONNECTOR_ID, str(command.connector_id))),
        )

    assert await scenario.submission.submit(EDITOR, original.draft_id, original.revision_id) == receipt
    reader = DatabasePinnedSdkSourceReader(scenario.database)
    with pytest.raises(PinnedSdkSourceUnavailable):
        await reader.read_pinned_targets(command.connector_id)

    with pytest.raises(PinnedSdkSourceUnavailable):
        await reader.read_pinned_bundle(command.connector_id)
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.store.read_snapshot(command.connector_id)
    assert failure.value.code == RevisionApplyErrorCode.NOT_ELIGIBLE


@pytest.mark.parametrize("condition,expected", [
    ("stale", RevisionApplyErrorCode.STALE),
    ("same", RevisionApplyErrorCode.ALREADY_ACTIVE),
    ("foreign", RevisionApplyErrorCode.CANDIDATE_NOT_FOUND),
    ("unshared", RevisionApplyErrorCode.UNAVAILABLE),
    ("unpublished", RevisionApplyErrorCode.NOT_ELIGIBLE),
    ("unchecked", RevisionApplyErrorCode.NOT_ELIGIBLE),
    ("invalid", RevisionApplyErrorCode.INVALID),
    ("inconclusive", RevisionApplyErrorCode.UNAVAILABLE),
    ("validator_unavailable", RevisionApplyErrorCode.UNAVAILABLE),
    ("identity", RevisionApplyErrorCode.INCOMPATIBLE),
    ("operation", RevisionApplyErrorCode.INCOMPATIBLE),
    ("required", RevisionApplyErrorCode.CONFIGURATION_REJECTED),
    ("offline", RevisionApplyErrorCode.CONFIGURATION_REJECTED),
    ("check_unavailable", RevisionApplyErrorCode.UNAVAILABLE),
])
async def test_rejected_application_has_no_discovery_event(
    scenario: RevisionApplyScenario, condition: str, expected: RevisionApplyErrorCode,
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    match condition:
        case "stale":
            command = replace(command, expected_active_revision_id=uuid4())
        case "same":
            command = replace(command, candidate_revision_id=original.revision_id)
        case "foreign":
            other = await scenario.drafts.create(EDITOR, "different draft")
            command = replace(command, candidate_revision_id=other.revision_id)
        case "unshared":
            async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                await session.delete(SHARED_DRAFT_TABLE, DeleteQuery(Equals(SHARED_DRAFT_ID, str(original.draft_id))))
        case "unpublished":
            publication = await create_connector_publishing_store(scenario.database)
            await publication.unpublish_connector(sdk_permission_id(command.connector_id))
        case "unchecked":
            await begin_saved_check(scenario.database, command.connector_id)
        case "invalid" | "inconclusive":
            scenario.runtime.validation_overrides[CANDIDATE_SOURCE] = ValidationOutcome(
                condition, ValidationChecks("failed", "not_checked", "not_checked", "not_checked"), (), False,
            )
        case "validator_unavailable":
            scenario.runtime.validation_overrides[CANDIDATE_SOURCE] = DraftValidationUnavailable("private failure")
        case "identity" | "operation" | "required":
            manifest = scenario.runtime.manifests[CANDIDATE_SOURCE]
            schema = loads(manifest.configuration_schema_json)
            schema["required"].append("language")
            updates = {
                "identity": {"connector_id": "different"},
                "operation": {"tools": manifest.tools[:1]},
                "required": {"configuration_schema_json": json_snapshot(schema)},
            }
            scenario.runtime.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update=updates[condition])
        case "offline" | "check_unavailable":
            _set_configuration_check_failure(scenario.runtime, condition)

    stream = DatabaseEventStream(scenario.database)
    checkpoint = (await stream.list_after(0, 20))[-1].sequence
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)

    assert str(failure.value) == expected.value
    assert failure.value.code == expected
    assert not await stream.list_after(checkpoint, 20)
    reader = DatabasePinnedSdkSourceReader(scenario.database)
    if condition == "unshared":
        with pytest.raises(PinnedSdkSourceUnavailable):
            await reader.read_pinned_bundle(command.connector_id)
    else:
        assert (await reader.read_pinned_bundle(command.connector_id)).source.source == BASELINE_SOURCE


def _set_configuration_check_failure(runtime: RevisionTestRuntime, condition: Literal["offline", "check_unavailable"]) -> None:
    if condition == "offline":
        runtime.check_result = ConnectorConfigurationCheckResult(
            valid=False, message="Enter another workspace identifier", field_messages={"workspace": "Use the assigned identifier"},
        )
    else:
        runtime.after_check = _malformed_configuration_check


async def _malformed_configuration_check() -> None:
    raise SdkExecutionError("Private contract failure")


@pytest.mark.parametrize("stage", ["prepare", "check"])
async def test_guest_runtime_failure_is_sanitized(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch, stage: Literal["prepare", "check"],
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)

    async def fail_prepare(_source: str) -> PreparedSdkConnector:
        raise OSError("private startup failure")

    if stage == "prepare":
        monkeypatch.setattr(scenario.runtime, "prepare", fail_prepare)
    else:
        scenario.runtime.after_check = _malformed_configuration_check

    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)

    assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE
    assert failure.value.__context__ is None
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision == original


@pytest.mark.parametrize("stage", ["prepare", "check"])
async def test_runtime_cancellation_does_not_switch_revision(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch, stage: Literal["prepare", "check"],
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    entered = Event()

    async def wait_for_cancellation() -> None:
        entered.set()
        await Event().wait()

    async def block_prepare(_source: str) -> PreparedSdkConnector:
        await wait_for_cancellation()
        pytest.fail("Preparation must not complete")

    if stage == "prepare":
        monkeypatch.setattr(scenario.runtime, "prepare", block_prepare)
    else:
        scenario.runtime.after_check = wait_for_cancellation

    task = create_task(scenario.application.apply(EDITOR, command))
    try:
        await wait_for(entered.wait(), timeout=2)
    finally:
        task.cancel()
    with pytest.raises(CancelledError):
        await task

    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision == original


async def test_unexpected_runtime_check_failure_propagates(scenario: RevisionApplyScenario) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    unexpected = ValueError("unexpected configuration check failure")

    async def fail_check() -> None:
        raise unexpected

    scenario.runtime.after_check = fail_check
    with pytest.raises(ValueError, match=r"^unexpected configuration check failure$") as failure:
        await scenario.application.apply(EDITOR, command)

    assert failure.value is unexpected


async def test_unreviewed_new_dependency_cannot_be_applied(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    manifest = scenario.runtime.manifests[CANDIDATE_SOURCE]
    scenario.runtime.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update={
        "http_targets": {"tracker": "Read issues"},
    })

    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)

    assert failure.value.code == RevisionApplyErrorCode.STATE_CHANGED
    assert not scenario.runtime.prepared
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision == original


@pytest.mark.parametrize("damage", ["output", "upload", "prompt", "resource", "handler", "check"])
async def test_runtime_manifest_must_match_reviewed_declarations(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch, damage: str,
) -> None:
    scenario.runtime.manifests[CANDIDATE_SOURCE] = mixed_revision(scenario.runtime.manifests[CANDIDATE_SOURCE])
    _, _, command = await prepare_apply_scenario(scenario)
    original_prepare = scenario.runtime.prepare

    async def alter_manifest(source: str) -> PreparedSdkConnector:
        prepared = await original_prepare(source)
        manifest = prepared.manifest
        match damage:
            case "output":
                del manifest["tools"][0]["output_schema"]
            case "upload":
                manifest["tools"][-1]["upload"] = "replacement"
            case "prompt":
                manifest["prompts"][0]["description"] = "Replacement"
            case "resource":
                manifest["resources"][1]["uri_template"] = "docs://replacement/{item}"
            case "handler":
                manifest["tools"][0]["handler_id"] = "tool:disabled"
            case "check":
                manifest["configuration_check_handler_id"] = "another_check"
        return PreparedSdkConnector(prepared.source, bytes.fromhex(prepared.source_sha256), json_snapshot(manifest))

    monkeypatch.setattr(scenario.runtime, "prepare", alter_manifest)
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)

    assert failure.value.code == RevisionApplyErrorCode.INVALID
    assert scenario.runtime.checked == []
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision.revision_id == command.expected_active_revision_id


@pytest.mark.parametrize("race,expected", [
    ("ask", RevisionApplyErrorCode.ASK_POLICY),
    ("configuration", RevisionApplyErrorCode.STATE_CHANGED),
    ("publication", RevisionApplyErrorCode.STATE_CHANGED),
])
async def test_apply_checks_current_commit_preconditions_after_offline_validation(
    scenario: RevisionApplyScenario, race: Literal["ask", "configuration", "publication"], expected: RevisionApplyErrorCode,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    stream = DatabaseEventStream(scenario.database)

    checkpoints: list[int] = []

    async def concurrent_commit() -> None:
        scoped_id = sdk_permission_id(command.connector_id)
        match race:
            case "ask":
                policy = DatabaseConnectorInvocationPolicyStore(scenario.database)
                await policy.compare_and_set_batch((ConnectorInvocationPolicyUpdate(
                    ConnectorInvocationPolicyKey("sdk", scoped_id, "disabled"), "ask", 0,
                ),))
            case "configuration":
                await save_settings(scenario.database, command.connector_id, {"workspace": "intervening"})
                await save_settings(scenario.database, command.connector_id, SAVED_VALUES)
            case "publication":
                publishing = await create_connector_publishing_store(scenario.database)
                await publishing.unpublish_connector(scoped_id)
                await publishing.publish_connector(scoped_id)
        checkpoints.append((await stream.list_after(0, 20))[-1].sequence)

    scenario.runtime.after_check = concurrent_commit
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)
    assert failure.value.code == expected
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision.revision_id == command.expected_active_revision_id
    checkpoint, = checkpoints
    assert not await stream.list_after(checkpoint, 20)


async def test_switch_rechecks_complete_inventory_after_offline_validation(scenario: RevisionApplyScenario) -> None:
    for source in (BASELINE_SOURCE, CANDIDATE_SOURCE):
        scenario.runtime.manifests[source] = mixed_revision(scenario.runtime.manifests[source])
    _, original, command = await prepare_apply_scenario(scenario)
    before = await scenario.store.read_snapshot(command.connector_id)
    capabilities = before.catalog.capabilities
    replacement = capabilities.prompts[0].model_copy(update={"description": "Unreviewed prompt"})
    changed = replace(before.catalog, capabilities=capabilities.model_copy(update={"prompts": (replacement,)}))

    async def change_inventory() -> None:
        identifier = str(command.connector_id)
        async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.upsert(MANAGED_INVENTORY_TABLE, UpsertCommand(
                key=ManagedInventoryKey(connector_id=identifier), row=inventory_row(identifier, changed, before.active_pin),
            ))

    scenario.runtime.after_check = change_inventory
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)

    assert failure.value.code == RevisionApplyErrorCode.STATE_CHANGED
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision == original


async def test_switch_rejects_an_invalid_metadata_pin_inside_the_write_session(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    open_session = scenario.database.session
    rejected_in_session: list[RevisionApplyErrorCode] = []

    @asynccontextmanager
    async def observe_rejection(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            try:
                yield session
            except RevisionApplyError as failure:
                rejected_in_session.append(failure.code)
                raise

    async def remove_shared_marker() -> None:
        async with open_session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(SHARED_DRAFT_TABLE, DeleteQuery(Equals(SHARED_DRAFT_ID, str(original.draft_id))))
        monkeypatch.setattr(scenario.database, "session", observe_rejection)

    scenario.runtime.after_check = remove_shared_marker
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)

    assert failure.value.code == RevisionApplyErrorCode.UNAVAILABLE
    assert rejected_in_session == [RevisionApplyErrorCode.UNAVAILABLE]


@pytest.mark.parametrize("stage,expected", [
    ("open", RevisionApplyErrorCode.UNAVAILABLE),
    ("acknowledge", RevisionApplyErrorCode.WRITE_UNCONFIRMED),
])
async def test_switch_distinguishes_unavailable_storage_from_unconfirmed_acknowledgement(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch,
    stage: Literal["open", "acknowledge"], expected: RevisionApplyErrorCode,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    open_session = scenario.database.session

    @asynccontextmanager
    async def lose_acknowledgement(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        if stage == "open":
            raise PersistenceOperationError("private storage failure")
        async with open_session(mode=mode) as session:
            yield session
        raise PersistenceOperationError("private acknowledgement failure")

    monkeypatch.setattr(scenario.database, "session", lose_acknowledgement)
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, command)

    assert failure.value.code == expected
    assert failure.value.__context__ is None
    active = command.expected_active_revision_id if stage == "open" else command.candidate_revision_id
    assert (await scenario.store.read_snapshot(command.connector_id)).active_pin.revision.revision_id == active


async def test_two_applications_from_the_same_pin_emit_one_event(scenario: RevisionApplyScenario) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    stream = DatabaseEventStream(scenario.database)
    checkpoint = (await stream.list_after(0, 20))[-1].sequence
    one_check_entered, both_checks_entered = Event(), Event()

    async def synchronize() -> None:
        if one_check_entered.is_set():
            both_checks_entered.set()
        one_check_entered.set()
        await both_checks_entered.wait()

    scenario.runtime.after_check = synchronize
    first = create_task(scenario.application.apply(EDITOR, command))
    await wait_for(one_check_entered.wait(), timeout=2)
    second = create_task(scenario.application.apply(AUTHOR, command))
    results = await wait_for(gather(first, second, return_exceptions=True), timeout=2)

    assert sum(isinstance(result, AppliedSdkRevision) for result in results) == 1
    failure, = (result for result in results if isinstance(result, RevisionApplyError))
    assert failure.code == RevisionApplyErrorCode.STALE
    assert len(await stream.list_after(checkpoint, 20)) == 1


async def test_configuration_write_rejects_revision_switch_and_returns_current_metadata_after_reload(
    scenario: RevisionApplyScenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    catalog = SdkConnectorCatalog(scenario.catalog)
    before = await catalog.read_configuration(command.connector_id)
    open_session = scenario.database.session

    @asynccontextmanager
    async def switch_before_write(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        monkeypatch.setattr(scenario.database, "session", open_session)
        await scenario.application.apply(EDITOR, command)
        async with open_session(mode=mode) as session:
            yield session

    monkeypatch.setattr(scenario.database, "session", switch_before_write)
    with pytest.raises(StaleConfiguration):
        await save_settings(scenario.database, command.connector_id, {"workspace": "reviewed"})
    switched = await catalog.read_configuration(command.connector_id)
    assert switched.configuration == before.configuration
    assert switched.active_revision_id != before.active_revision_id
    updated = await save_settings(scenario.database, command.connector_id, {"workspace": "reviewed"})

    assert before.connector.name == "Original"
    assert isinstance(updated, ManagedConnectorConfiguration)
    assert updated.connector.name == "Candidate"
    assert updated.connector.configured
    assert {field.name for field in updated.fields} == {"workspace", "language"}
    assert updated.configuration == SavedConfiguration({"workspace": "reviewed"})
    assert updated == await catalog.read_configuration(command.connector_id)


async def test_configuration_write_rejects_values_validated_against_obsolete_fields(scenario: RevisionApplyScenario) -> None:
    _, _, command = await prepare_apply_scenario(scenario)
    catalog = SdkConnectorCatalog(scenario.catalog)
    manifest = scenario.runtime.manifests[CANDIDATE_SOURCE]
    schema = loads(manifest.configuration_schema_json)
    schema["properties"]["workspace"]["enum"] = [SAVED_VALUES["workspace"]]
    scenario.runtime.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update={
        "configuration_schema_json": json_snapshot(schema),
    })
    await scenario.application.apply(EDITOR, command)

    result = await save_settings(scenario.database, command.connector_id, {"workspace": "valid only under the old schema"})

    assert result == ConfigurationFieldRejection("invalid_choice", "workspace")
    assert await scenario.readiness.is_ready(command.connector_id)
    assert (await catalog.read_configuration(command.connector_id)).configuration == SavedConfiguration(SAVED_VALUES)
