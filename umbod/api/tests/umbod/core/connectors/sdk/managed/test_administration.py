from dataclasses import replace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.support.explicit_group_grants import register_group_instance
from tests.support.sdk_configuration import ready_snapshot, save_settings
from tests.support.sdk_revision_application import AUTHOR, CANDIDATE_SOURCE, SAVED_VALUES, RevisionApplyScenario, RevisionTestRuntime
from umbod.core.connectors.sdk.managed import ManagedConnectorReceipt, ManagedSdkReadiness
from umbod.core.connectors.sdk.managed.administration import ManagedSdkAdministration, SdkCapabilitiesNotFound, SdkRuntimeConflict
from umbod.core.connectors.sdk.managed.catalog_models import SavedConfiguration, StaleConfiguration
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import Database, TransactionMode
from umbod.core.system_settings.provider_exposure import save_exposure_state
from umbod.core.tool_exposure import Exposure, ExposureMode, ExposureState, ProviderExposure

pytestmark = pytest.mark.asyncio


@pytest.fixture
def scenario(catalog_database: Database) -> RevisionApplyScenario:
    return RevisionApplyScenario(catalog_database, RevisionTestRuntime())


@pytest_asyncio.fixture
async def connector(scenario: RevisionApplyScenario) -> UUID:
    draft = await scenario.drafts.create(AUTHOR, CANDIDATE_SOURCE)
    receipt = await scenario.submission.submit(AUTHOR, draft.draft_id, draft.revision_id)
    assert isinstance(receipt, ManagedConnectorReceipt)
    return receipt.connector_id


@pytest_asyncio.fixture
async def administration(scenario: RevisionApplyScenario) -> ManagedSdkAdministration:
    return await create_managed_sdk_administration(
        scenario.database, scenario.runtime, scenario.http, supported_deployment=True,
    )


@pytest.mark.parametrize("mode", ["direct", "deferred", "code_mode"])
async def test_publication_is_independent_of_group_exposure(
    scenario: RevisionApplyScenario, connector: UUID, administration: ManagedSdkAdministration, mode: ExposureMode,
) -> None:
    await register_group_instance(scenario.database, "readers")
    exposure = ExposureState(revision=1, policy=ProviderExposure(groups={"readers": Exposure(mode=mode)}))
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await save_exposure_state(session, f"connector:{sdk_permission_id(connector)}", exposure)

    with pytest.raises(SdkRuntimeConflict) as raised:
        await administration.publish(connector)
    assert raised.value.reason == "not_configured"
    await save_settings(scenario.database, connector, SAVED_VALUES)
    await administration.publish(connector)

    state = await administration.runtime_state(connector)
    assert state.published and state.ready
    assert state.tools and not any(tool.enabled for tool in state.tools)


@pytest.mark.parametrize("supported", [True, False])
async def test_unknown_tool_precedes_deployment_eligibility(
    scenario: RevisionApplyScenario, connector: UUID, supported: bool,
) -> None:
    administration = await create_managed_sdk_administration(
        scenario.database, scenario.runtime, scenario.http, supported_deployment=supported,
    )
    result = await administration.validate_capability_changes(
        connector, frozenset({("tool", "greet"), ("tool", "Greet")}), enables_capabilities=True, changes_policy=True,
    )
    assert isinstance(result, SdkCapabilitiesNotFound)
    assert not scenario.runtime.prepared


@pytest.mark.parametrize("valid", [True, False])
async def test_proposed_result_is_discarded_after_concurrent_settings_change(
    scenario: RevisionApplyScenario, connector: UUID, administration: ManagedSdkAdministration, valid: bool,
) -> None:
    original = await scenario.catalog.read_configuration(connector)

    async def concurrent_save() -> None:
        await save_settings(scenario.database, connector, SAVED_VALUES)

    scenario.runtime.after_check = concurrent_save
    scenario.runtime.check_result = ConnectorConfigurationCheckResult(valid=valid)
    with pytest.raises(StaleConfiguration):
        await administration.check_configuration(original, {"workspace": "proposed"})

    assert scenario.runtime.checked == [{"workspace": "proposed"}]
    current = await scenario.catalog.read_configuration(connector)
    assert current.generation != original.generation
    assert current.configuration == SavedConfiguration(SAVED_VALUES)
    assert (await administration.runtime_status(connector)).ready


async def test_proposed_check_uses_original_revision_before_runtime_execution(
    scenario: RevisionApplyScenario, connector: UUID, administration: ManagedSdkAdministration, monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = await scenario.catalog.read_configuration(connector)
    original_revision = uuid4()
    original = replace(current, active_revision_id=str(original_revision))
    checked: list[UUID] = []
    check = ManagedSdkReadiness.check_proposed

    async def record_pin(
        readiness: ManagedSdkReadiness, connector_id: UUID, revision_id: UUID, configuration: SavedConfiguration,
    ) -> ConnectorConfigurationCheckResult:
        checked.append(revision_id)
        return await check(readiness, connector_id, revision_id, configuration)

    monkeypatch.setattr(ManagedSdkReadiness, "check_proposed", record_pin)
    with pytest.raises(StaleConfiguration):
        await administration.check_configuration(original, SAVED_VALUES)
    assert checked == [original_revision]
    assert not scenario.runtime.prepared


async def test_rejected_proposal_preserves_published_ready_generation(
    scenario: RevisionApplyScenario, connector: UUID, administration: ManagedSdkAdministration,
) -> None:
    await save_settings(scenario.database, connector, SAVED_VALUES)
    await administration.publish(connector)
    before = await ready_snapshot(scenario.database, connector)
    current = await scenario.catalog.read_configuration(connector)
    scenario.runtime.check_result = ConnectorConfigurationCheckResult(valid=False)

    result = await administration.check_configuration(current, {"workspace": "proposed"})

    assert result == scenario.runtime.check_result
    assert scenario.runtime.checked[-1] == {"workspace": "proposed"}
    assert await ready_snapshot(scenario.database, connector) == before
    assert (await administration.runtime_status(connector)).published
