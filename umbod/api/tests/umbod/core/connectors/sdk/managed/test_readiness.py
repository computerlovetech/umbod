from collections.abc import Callable
from dataclasses import replace
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue, SecretStr
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.support.sdk_inventory import http_inventory, tool_capabilities
from tests.support.sdk_configuration import allow_commit, ready_snapshot
from tests.support.sdk_revision_application import AUTHOR, CANDIDATE_SOURCE, RevisionApplyScenario, RevisionTestRuntime
from umbod.core.connectors.sdk.managed import ManagedConnectorReceipt
from umbod.core.connectors.sdk.managed.binding_batch import BindingBatch, BindingBatchService
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration, create_target_readiness
from umbod.core.connectors.sdk.managed.http_authentication import BearerSdkHttp
from umbod.core.persistence import Database, TransactionMode
from umbod.core.connectors.sdk.contracts import SdkManifest, PreparedSdkConnector
from umbod.core.connectors.sdk.draft_validation.models import validated_manifest_snapshot
from umbod.core.connectors.sdk.managed.configuration_schema import inactive_connector_snapshot
from umbod.core.connectors.sdk.managed.evidence import snapshot_digest
from umbod.core.connectors.sdk.managed import (
    ManagedSdkReadiness,
    SdkReadinessMissing,
    SavedConfigurationGeneration,
)
from umbod.core.connectors.sdk.managed.catalog_models import (
    ManagedInventory,
    ManagedInventoryAvailable,
    ManagedInventoryUnavailable,
    SavedConfiguration,
    StaleConfiguration,
)
from umbod.core.connectors.sdk.drafts import DraftReceipt
from umbod.core.connectors.sdk.managed.http_inventory import HttpCatalogEvidence, ManagedHttpTargetDeclaration
from umbod.core.connectors.sdk.managed.pinned_source import (
    EffectiveSdkPin, PinnedSdkBundle, PinnedTargets, PinnedSdkSource, PinnedSdkSourceUnavailable,
)
from umbod.core.connectors.sdk.managed.readiness_ports import SavedSdkReadiness
from umbod.core.connectors.sdk.ports import SdkExecutionError
from umbod.core.connectors.sdk.validation import json_snapshot


def _manifest() -> SdkManifest:
    return {
        "manifest_version": 2,
        "http_targets": {},
        "connector_id": "manifest-identity",
        "display_name": "Probe",
        "description": "SDK probe",
        "capability_description": "Probe",
        "configuration_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "configuration_check_handler_id": "configuration_check",
        "tools": [{
            "operation_name": "probe", "handler_id": "tool:probe", "description": "Probe",
            "input_schema": {"type": "object"},
        }],
    }


class ReadinessScenario:
    def __init__(self) -> None:
        self.connector_id = uuid4()
        self.source = "pinned source"
        self.pin = EffectiveSdkPin(
            DraftReceipt(uuid4(), uuid4(), sha256(self.source.encode()).hexdigest()), "offline",
        )
        self.source_available = True
        self.http_targets: tuple[ManagedHttpTargetDeclaration, ...] = ()
        self.inventory: ManagedInventory = ManagedInventoryAvailable(
            tool_capabilities("probe", "Probe", {"type": "object"}), (HttpCatalogEvidence("", {}, {}),),
        )
        self.manifest = _manifest()
        self.snapshot = inactive_connector_snapshot(validated_manifest_snapshot(self.manifest))
        self.saved: SavedConfigurationGeneration | SdkReadinessMissing = SavedConfigurationGeneration(uuid4(), {})
        self.ready: SavedConfigurationGeneration | SdkReadinessMissing = SdkReadinessMissing.NOT_READY
        self.checked_result: ConnectorConfigurationCheckResult | SdkExecutionError = ConnectorConfigurationCheckResult(valid=True)
        self.on_check: Callable[[], None] = lambda: None
        self.rejected_generations: list[UUID] = []
        self.prepared_sources: list[str] = []
        self.checks: list[dict[str, JsonValue]] = []

    def service(self) -> ManagedSdkReadiness:
        return ManagedSdkReadiness(self, self, self)

    async def read_pinned_bundle(self, connector_id: UUID) -> PinnedSdkBundle:
        assert connector_id == self.connector_id
        if not self.source_available or not isinstance(self.inventory, ManagedInventoryAvailable):
            raise PinnedSdkSourceUnavailable()
        source = PinnedSdkSource(self.source, sha256(self.source.encode()).hexdigest())
        targets = http_inventory(*self.http_targets)
        digest = snapshot_digest(replace(self.snapshot, targets=targets), self.pin)
        return PinnedSdkBundle(self.pin, source, self.inventory, targets, digest)

    async def read_pinned_targets(self, connector_id: UUID) -> PinnedTargets:
        assert connector_id == self.connector_id
        if not self.source_available:
            raise PinnedSdkSourceUnavailable()
        return PinnedTargets(self.pin, http_inventory(*self.http_targets))

    async def prepare(self, source: str) -> PreparedSdkConnector:
        self.prepared_sources.append(source)
        return PreparedSdkConnector(source, sha256(source.encode()).digest(), json_snapshot(self.manifest))

    async def check_configuration(
        self, connector: PreparedSdkConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        assert connector.source == self.source
        self.checks.append(configuration)
        self.on_check()
        if isinstance(self.checked_result, SdkExecutionError):
            raise self.checked_result
        return self.checked_result

    async def read_status(self, connector_id: UUID) -> SavedSdkReadiness:
        assert connector_id == self.connector_id
        return "unchecked" if isinstance(self.saved, SavedConfigurationGeneration) else "not_configured"

    async def begin_configuration_check(
        self, connector_id: UUID, expected_pin: EffectiveSdkPin,
    ) -> SavedConfigurationGeneration | SdkReadinessMissing:
        assert connector_id == self.connector_id
        assert expected_pin == self.pin
        self.ready = SdkReadinessMissing.NOT_READY
        if isinstance(self.saved, SavedConfigurationGeneration):
            self.saved = SavedConfigurationGeneration(uuid4(), self.saved.values)
        return self.saved

    async def record_ready(self, connector_id: UUID, checked_generation: UUID) -> bool:
        assert connector_id == self.connector_id
        if not isinstance(self.saved, SavedConfigurationGeneration) or self.saved.generation != checked_generation:
            return False
        self.ready = self.saved
        return True

    async def record_rejected(self, connector_id: UUID, checked_generation: UUID) -> None:
        assert connector_id == self.connector_id
        self.rejected_generations.append(checked_generation)

    def simulate_configuration_change(self) -> None:
        self.saved = SavedConfigurationGeneration(uuid4(), {"workspace": "new"})
        self.ready = SdkReadinessMissing.NOT_READY


@pytest.mark.asyncio
async def test_readiness_checks_explicit_empty_configuration_with_no_http_grants() -> None:
    scenario = ReadinessScenario()
    service = scenario.service()

    assert await service.recheck(scenario.connector_id) == "ready"
    assert scenario.checks == [{}]
    assert scenario.ready == scenario.saved
    prepared = await service.prepare_pinned(scenario.connector_id)
    assert isinstance(prepared, PreparedSdkConnector)
    assert prepared.source == scenario.source
    assert scenario.prepared_sources == [scenario.source, scenario.source]
    assert len(scenario.checks) == 1


@pytest.mark.asyncio
async def test_readiness_rejects_v1_without_running_configuration_check(monkeypatch: pytest.MonkeyPatch) -> None:
    scenario = ReadinessScenario()
    monkeypatch.setitem(scenario.manifest, "manifest_version", 1)

    assert await scenario.service().recheck(scenario.connector_id) == "not_ready"
    assert scenario.checks == []


@pytest.mark.asyncio
async def test_mixed_manifest_without_prompt_evidence_cannot_pin_an_ordinary_tool() -> None:
    scenario = ReadinessScenario()
    scenario.manifest.update({
        "manifest_version": 3,
        "configuration_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "prompts": [{
            "name": "probe", "description": "Render", "handler_id": "prompt:probe",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        }],
        "resources": [],
    })
    service = scenario.service()

    assert await service.recheck(scenario.connector_id) == "not_ready"
    assert await service.prepare_pinned(scenario.connector_id) is SdkReadinessMissing.NOT_READY

    assert scenario.checks == []


@pytest.mark.asyncio
async def test_readiness_requires_exact_pinned_targets_and_checks_without_http_access() -> None:
    scenario = ReadinessScenario()
    scenario.http_targets = (ManagedHttpTargetDeclaration(target_id="tracker", description="Read tracker"),)
    service = scenario.service()

    assert await service.recheck(scenario.connector_id) == "not_ready"
    scenario.manifest["http_targets"] = {"tracker": "Different purpose"}
    assert await service.recheck(scenario.connector_id) == "not_ready"
    assert scenario.checks == []

    scenario.manifest["http_targets"] = {"tracker": "Read tracker"}
    assert await service.recheck(scenario.connector_id) == "ready"
    assert scenario.checks == [{}]


@pytest.mark.asyncio
async def test_missing_saved_configuration_does_not_prepare_guest_source() -> None:
    scenario = ReadinessScenario()
    scenario.saved = SdkReadinessMissing.NOT_READY

    assert await scenario.service().recheck(scenario.connector_id) == "not_ready"
    assert scenario.prepared_sources == []
    assert scenario.checks == []


@pytest.mark.asyncio
async def test_unavailable_catalog_and_source_cannot_prepare_guest_source() -> None:
    scenario = ReadinessScenario()
    service = scenario.service()
    scenario.source_available = False
    assert await service.recheck(scenario.connector_id) == "not_ready"

    scenario.source_available = True
    scenario.inventory = ManagedInventoryUnavailable.NOT_SAVED
    assert await service.recheck(scenario.connector_id) == "not_ready"
    assert await service.prepare_pinned(scenario.connector_id) is SdkReadinessMissing.NOT_READY
    assert scenario.prepared_sources == []
    assert scenario.checks == []


@pytest.mark.parametrize("operation_name", ["has/slash", "x" * 87])
@pytest.mark.asyncio
async def test_unaddressable_catalog_cannot_prepare_guest_source(operation_name: str) -> None:
    scenario = ReadinessScenario()
    scenario.inventory = ManagedInventoryAvailable(
        tool_capabilities(operation_name, "Probe", {"type": "object"}), (HttpCatalogEvidence("", {}, {}),),
    )
    service = scenario.service()

    assert await service.recheck(scenario.connector_id) == "not_ready"
    assert await service.prepare_pinned(scenario.connector_id) is SdkReadinessMissing.NOT_READY
    assert scenario.prepared_sources == []
    assert scenario.checks == []


@pytest.mark.parametrize("mismatch", ["targets", "name", "description", "schema", "output", "handler", "check", "settings"])
@pytest.mark.asyncio
async def test_prepared_manifest_must_match_supported_pinned_tool_catalog(mismatch: str) -> None:
    scenario = ReadinessScenario()
    scenario.ready = scenario.saved
    tool = scenario.manifest["tools"][0]
    match mismatch:
        case "targets":
            scenario.manifest["http_targets"] = {"tracker": "Read issues"}
        case "name":
            tool["operation_name"] = "other"
        case "description":
            tool["description"] = "Different"
        case "schema":
            tool["input_schema"] = {"type": "array"}
        case "output":
            tool["output_schema"] = {}
        case "handler":
            tool["handler_id"] = "tool:other"
        case "check":
            scenario.manifest["configuration_check_handler_id"] = "unreviewed"
        case "settings":
            scenario.manifest["configuration_schema"]["properties"] = {"added": {"type": "boolean"}}

    assert await scenario.service().recheck(scenario.connector_id) == "not_ready"
    assert scenario.checks == []
    assert scenario.ready is SdkReadinessMissing.NOT_READY


@pytest.mark.parametrize(("failure", "is_rejection"), [
    (ConnectorConfigurationCheckResult(valid=False, message="Enter a workspace identifier"), True),
    (SdkExecutionError("configuration check timed out"), False),
])
@pytest.mark.asyncio
async def test_rejected_or_unavailable_check_never_records_readiness(
    failure: ConnectorConfigurationCheckResult | SdkExecutionError, is_rejection: bool,
) -> None:
    scenario = ReadinessScenario()
    scenario.checked_result = failure

    assert await scenario.service().recheck(scenario.connector_id) == ("not_ready" if is_rejection else "unavailable")
    assert scenario.ready is SdkReadinessMissing.NOT_READY
    assert isinstance(scenario.saved, SavedConfigurationGeneration)
    assert scenario.rejected_generations == ([scenario.saved.generation] if is_rejection else [])


@pytest.mark.asyncio
async def test_failed_recheck_withdraws_previous_readiness() -> None:
    scenario = ReadinessScenario()
    service = scenario.service()
    assert await service.recheck(scenario.connector_id) == "ready"
    scenario.checked_result = ConnectorConfigurationCheckResult(valid=False)

    assert await service.recheck(scenario.connector_id) == "not_ready"
    assert scenario.ready is SdkReadinessMissing.NOT_READY


@pytest.mark.parametrize("direction", ["input_schema", "output_schema"])
@pytest.mark.asyncio
async def test_managed_check_rejects_unbounded_regex_schema(direction: str) -> None:
    scenario = ReadinessScenario()
    regex_schema = {"type": "object", "properties": {"name": {"type": "string", "pattern": "a+"}}}
    if direction == "input_schema":
        scenario.inventory = ManagedInventoryAvailable(
            tool_capabilities("probe", "Probe", regex_schema), (HttpCatalogEvidence("", {}, {}),),
        )
        scenario.manifest["tools"][0]["input_schema"] = regex_schema
    else:
        scenario.manifest["tools"][0]["output_schema"] = regex_schema

    assert await scenario.service().recheck(scenario.connector_id) == "not_ready"
    assert scenario.checks == []


@pytest.mark.asyncio
async def test_check_result_cannot_mark_a_replacement_generation_ready() -> None:
    scenario = ReadinessScenario()
    scenario.on_check = scenario.simulate_configuration_change

    assert await scenario.service().recheck(scenario.connector_id) == "not_ready"
    assert scenario.ready is SdkReadinessMissing.NOT_READY


@pytest.mark.asyncio
async def test_proposed_check_discards_result_after_revision_changes() -> None:
    scenario = ReadinessScenario()

    def switch_revision() -> None:
        scenario.pin = replace(scenario.pin, revision=replace(scenario.pin.revision, revision_id=uuid4()))

    scenario.on_check = switch_revision

    with pytest.raises(StaleConfiguration):
        await scenario.service().check_proposed(scenario.connector_id, scenario.pin.revision.revision_id, SavedConfiguration({}))


@pytest.mark.asyncio
async def test_proposed_check_rejects_a_stale_revision_before_runtime_validation() -> None:
    scenario = ReadinessScenario()
    with pytest.raises(StaleConfiguration):
        await scenario.service().check_proposed(scenario.connector_id, uuid4(), SavedConfiguration({}))
    assert scenario.checks == []


@pytest.mark.asyncio
async def test_mixed_candidate_checks_only_settings_once_and_isolates_runtime_mutation(catalog_database: Database) -> None:
    runtime = RevisionTestRuntime()
    manifest = runtime.manifests[CANDIDATE_SOURCE]
    runtime.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update={"http_targets": {"issues": "Issues"}})
    scenario = RevisionApplyScenario(catalog_database, runtime)
    draft = await scenario.drafts.create(AUTHOR, CANDIDATE_SOURCE)
    receipt = await scenario.submission.submit(AUTHOR, draft.draft_id, draft.revision_id)
    assert isinstance(receipt, ManagedConnectorReceipt)
    connector = receipt.connector_id
    current = await scenario.catalog.read_configuration(connector)
    bearer = BearerSdkHttp(authentication_type="bearer", origin="https://api.example.test", bearer_token=SecretStr("private"))
    command = BindingBatch(
        connector, draft.revision_id, current.revision, {"workspace": "original"}, {"issues": bearer}, {},
        frozenset({"expected_active_revision_id", "expected_revision", "configuration", "http_targets", "expected_http_versions"}),
    )
    service = BindingBatchService(scenario.http, "review-key", create_target_readiness(catalog_database, scenario.http))
    administration = await create_managed_sdk_administration(catalog_database, runtime, scenario.http, supported_deployment=True)

    async def mutate_input() -> None:
        assert runtime.checked == [{"workspace": "original"}]
        runtime.checked[0]["workspace"] = "mutated by runtime"

    runtime.after_check = mutate_input
    async with catalog_database.read_session() as session:
        target = await service.prepare_in_session(session, command, interaction_id=uuid4(), issuer="issuer", subject="subject")
        prepared = await service.stage_in_session(session, target, command)

    checked = await service.validate(prepared, administration.check_settings)
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await service.apply_in_session(session, prepared, checked, guard=allow_commit)

    assert runtime.checked == [{"workspace": "mutated by runtime"}]
    assert (await ready_snapshot(catalog_database, connector)).values == {"workspace": "original"}
    assert "issues" in (await scenario.http.read(connector)).configured
