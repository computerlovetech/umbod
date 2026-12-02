from collections.abc import Callable
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from umbod.core.connectors.portable.contracts import PortableHttpAccess, PortableManifest, PreparedPortableConnector
from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.core.connectors.portable.managed import (
    ManagedPortableReadiness,
    PortableReadinessMissing,
    SavedConfigurationGeneration,
)
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedToolInventory,
    ManagedToolInventoryAvailable,
    ManagedToolInventoryUnavailable,
)
from umbod.core.connectors.portable.drafts import DraftReceipt
from umbod.core.connectors.portable.managed.pinned_source import (
    EffectivePortablePin, PinnedPortableBundle, PinnedPortableSource, PinnedPortableSourceUnavailable,
)
from umbod.core.connectors.portable.ports import PortableExecutionError
from umbod.core.connectors.portable.validation import json_snapshot


class ReadinessScenario:
    def __init__(self) -> None:
        self.connector_id = uuid4()
        self.source = "pinned source"
        self.pin = EffectivePortablePin(
            DraftReceipt(uuid4(), uuid4(), sha256(self.source.encode()).hexdigest()), "offline",
        )
        self.source_available = True
        self.inventory: ManagedToolInventory = ManagedToolInventoryAvailable((
            PortableToolDescription(operation_name="probe", description="Probe", input_schema={"type": "object"}),
        ))
        self.manifest: PortableManifest = {
            "manifest_version": 1,
            "connector_id": "manifest-identity",
            "display_name": "Probe",
            "description": "Portable probe",
            "capability_description": "Probe",
            "configuration_schema": {"type": "object"},
            "configuration_check_handler_id": "configuration_check",
            "tools": [{
                "operation_name": "probe", "handler_id": "tool:probe", "description": "Probe",
                "input_schema": {"type": "object"},
            }],
        }
        self.saved: SavedConfigurationGeneration | PortableReadinessMissing = SavedConfigurationGeneration(uuid4(), {})
        self.ready: SavedConfigurationGeneration | PortableReadinessMissing = PortableReadinessMissing.NOT_READY
        self.checked_result: bool | PortableExecutionError = True
        self.on_check: Callable[[], None] = lambda: None
        self.rejected_generations: list[UUID] = []
        self.prepared_sources: list[str] = []
        self.checks: list[tuple[dict[str, JsonValue], PortableHttpAccess]] = []

    def service(self) -> ManagedPortableReadiness:
        return ManagedPortableReadiness(self, self, self)

    async def read_pinned_bundle(self, connector_id: UUID) -> PinnedPortableBundle:
        if not isinstance(self.inventory, ManagedToolInventoryAvailable):
            raise PinnedPortableSourceUnavailable()
        return PinnedPortableBundle(self.pin, await self.read_pinned_source(connector_id), self.inventory)

    async def read_pin_metadata(self, connector_id: UUID) -> EffectivePortablePin:
        assert connector_id == self.connector_id
        if not self.source_available:
            raise PinnedPortableSourceUnavailable()
        return self.pin

    async def read_pinned_source(self, connector_id: UUID) -> PinnedPortableSource:
        assert connector_id == self.connector_id
        if not self.source_available:
            raise PinnedPortableSourceUnavailable()
        return PinnedPortableSource(self.source, sha256(self.source.encode()).hexdigest())

    async def prepare(self, source: str) -> PreparedPortableConnector:
        self.prepared_sources.append(source)
        return PreparedPortableConnector(source, sha256(source.encode()).digest(), json_snapshot(self.manifest))

    async def check_configuration(
        self, connector: PreparedPortableConnector, configuration: dict[str, JsonValue], access: PortableHttpAccess,
    ) -> bool:
        assert connector.source == self.source
        self.checks.append((configuration, access))
        self.on_check()
        if isinstance(self.checked_result, PortableExecutionError):
            raise self.checked_result
        return self.checked_result

    async def begin_configuration_check(
        self, connector_id: UUID,
    ) -> SavedConfigurationGeneration | PortableReadinessMissing:
        assert connector_id == self.connector_id
        self.ready = PortableReadinessMissing.NOT_READY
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

    def replace_configuration(self) -> None:
        self.saved = SavedConfigurationGeneration(uuid4(), {"workspace": "new"})
        self.ready = PortableReadinessMissing.NOT_READY


@pytest.mark.asyncio
async def test_readiness_checks_explicit_empty_configuration_with_no_http_grants() -> None:
    scenario = ReadinessScenario()
    service = scenario.service()

    assert await service.establish(scenario.connector_id)
    assert scenario.checks == [({}, PortableHttpAccess(frozenset(), frozenset()))]
    assert scenario.ready == scenario.saved
    prepared = await service.prepare_pinned(scenario.connector_id)
    assert isinstance(prepared, PreparedPortableConnector)
    assert prepared.source == scenario.source
    assert scenario.prepared_sources == [scenario.source, scenario.source]
    assert len(scenario.checks) == 1


@pytest.mark.asyncio
async def test_missing_saved_configuration_does_not_prepare_guest_source() -> None:
    scenario = ReadinessScenario()
    scenario.saved = PortableReadinessMissing.NOT_READY

    assert not await scenario.service().establish(scenario.connector_id)
    assert scenario.prepared_sources == []
    assert scenario.checks == []


@pytest.mark.asyncio
async def test_unavailable_catalog_and_source_cannot_prepare_guest_source() -> None:
    scenario = ReadinessScenario()
    service = scenario.service()
    scenario.source_available = False
    assert not await service.establish(scenario.connector_id)

    scenario.source_available = True
    scenario.inventory = ManagedToolInventoryUnavailable.NOT_SAVED
    assert not await service.establish(scenario.connector_id)
    assert await service.prepare_pinned(scenario.connector_id) is PortableReadinessMissing.NOT_READY
    assert scenario.prepared_sources == []
    assert scenario.checks == []


@pytest.mark.parametrize("operation_name", ["has/slash", "x" * 87])
@pytest.mark.asyncio
async def test_unaddressable_catalog_cannot_prepare_guest_source(operation_name: str) -> None:
    scenario = ReadinessScenario()
    scenario.inventory = ManagedToolInventoryAvailable((
        PortableToolDescription(operation_name=operation_name, description="Probe", input_schema={"type": "object"}),
    ))
    service = scenario.service()

    assert not await service.establish(scenario.connector_id)
    assert await service.prepare_pinned(scenario.connector_id) is PortableReadinessMissing.NOT_READY
    assert scenario.prepared_sources == []
    assert scenario.checks == []


@pytest.mark.parametrize("mismatch", ["version", "name", "description", "schema"])
@pytest.mark.asyncio
async def test_prepared_manifest_must_match_supported_pinned_tool_catalog(mismatch: str) -> None:
    scenario = ReadinessScenario()
    tool = scenario.manifest["tools"][0]
    match mismatch:
        case "version":
            scenario.manifest["manifest_version"] = 2
        case "name":
            tool["operation_name"] = "other"
        case "description":
            tool["description"] = "Different"
        case "schema":
            tool["input_schema"] = {"type": "array"}

    assert not await scenario.service().establish(scenario.connector_id)
    assert scenario.checks == []


@pytest.mark.parametrize("failure", [False, PortableExecutionError("configuration check timed out")])
@pytest.mark.asyncio
async def test_rejected_or_unavailable_check_never_records_readiness(failure: bool | PortableExecutionError) -> None:
    scenario = ReadinessScenario()
    scenario.checked_result = failure
    service = scenario.service()

    assert not await service.establish(scenario.connector_id)
    assert scenario.ready is PortableReadinessMissing.NOT_READY


@pytest.mark.asyncio
async def test_failed_recheck_withdraws_previous_readiness() -> None:
    scenario = ReadinessScenario()
    service = scenario.service()
    assert await service.establish(scenario.connector_id)
    scenario.checked_result = False

    assert not await service.establish(scenario.connector_id)
    assert scenario.ready is PortableReadinessMissing.NOT_READY


@pytest.mark.parametrize("direction", ["input_schema", "output_schema"])
@pytest.mark.asyncio
async def test_managed_check_rejects_unbounded_regex_schema(direction: str) -> None:
    scenario = ReadinessScenario()
    regex_schema = {"type": "object", "properties": {"name": {"type": "string", "pattern": "a+"}}}
    if direction == "input_schema":
        scenario.inventory = ManagedToolInventoryAvailable((
            PortableToolDescription(operation_name="probe", description="Probe", input_schema=regex_schema),
        ))
        scenario.manifest["tools"][0]["input_schema"] = regex_schema
    else:
        scenario.manifest["tools"][0]["output_schema"] = regex_schema

    assert not await scenario.service().establish(scenario.connector_id)
    assert scenario.checks == []


@pytest.mark.asyncio
async def test_check_result_cannot_mark_a_replacement_generation_ready() -> None:
    scenario = ReadinessScenario()
    scenario.on_check = scenario.replace_configuration

    assert not await scenario.service().establish(scenario.connector_id)
    assert scenario.ready is PortableReadinessMissing.NOT_READY
