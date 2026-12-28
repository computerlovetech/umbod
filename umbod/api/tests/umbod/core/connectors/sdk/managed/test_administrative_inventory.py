import pytest

from tests.support.sdk_configuration import begin_saved_check, configuration_targets
from tests.support.sdk_revision_application import RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.connectors.sdk.managed.administrative_inventory import ManagedAdministrativeInventory
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["unchecked", "rejected"])
async def test_unready_settings_remain_publishable_without_runtime_preparation(catalog_database: Database, status: str) -> None:
    scenario = RevisionApplyScenario(catalog_database, RevisionTestRuntime())
    receipt, _, _ = await prepare_apply_scenario(scenario)
    connector = receipt.connector_id
    publication = await create_connector_publishing_store(catalog_database)
    await publication.unpublish_connector(sdk_permission_id(connector))
    saved = await begin_saved_check(catalog_database, connector)
    if status == "rejected":
        await scenario.readiness.record_rejected(connector, saved.generation)
    assert await scenario.readiness.read_status(connector) == status
    inventory = ManagedAdministrativeInventory(catalog_database, configuration_targets(catalog_database), lambda: True)

    summary, = await inventory.list_connectors()

    assert summary.connector.configured and not summary.ready
    assert summary.available_actions == ("configure", "publish")
    assert not scenario.runtime.prepared
