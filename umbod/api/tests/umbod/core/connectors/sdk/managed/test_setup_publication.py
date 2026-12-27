from datetime import datetime
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from tests.support.sdk_configuration import allow_commit, put_binding, save_settings
from tests.support.sdk_revision_application import (
    AUTHOR, CANDIDATE_SOURCE, SAVED_VALUES, RevisionApplyScenario, RevisionTestRuntime,
)
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.sdk.managed.catalog_models import SavedConfiguration
from umbod.core.connectors.sdk.managed.administration import ManagedSdkAdministration, SdkRuntimeConflict
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration
from umbod.core.connectors.sdk.managed.http_authentication import SdkHttpAuthenticationKey, UnauthenticatedSdkHttp
from umbod.core.connectors.sdk.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.sdk.setup import (
    create_sdk_setup, http_approvals,
    HttpTargetProposal, PrepareSetup, Ready, WaitingForUser, utc_now,
)
from umbod.core.persistence import Database

pytestmark = pytest.mark.asyncio

_PUBLIC = UnauthenticatedSdkHttp(origin="https://tracker.example", authentication_type="none")


@pytest.fixture
def scenario(catalog_database: Database) -> RevisionApplyScenario:
    runtime = RevisionTestRuntime()
    runtime.manifests[CANDIDATE_SOURCE] = runtime.manifests[CANDIDATE_SOURCE].model_copy(
        update={"http_targets": {"tracker": "Read issues"}},
    )
    return RevisionApplyScenario(catalog_database, runtime)


@pytest_asyncio.fixture
async def administration(scenario: RevisionApplyScenario) -> ManagedSdkAdministration:
    return await create_managed_sdk_administration(
        scenario.database, scenario.runtime, scenario.http, supported_deployment=True,
    )


@pytest_asyncio.fixture
async def review(scenario: RevisionApplyScenario) -> WaitingForUser:
    draft = await scenario.drafts.create(AUTHOR, CANDIDATE_SOURCE)
    receipt = await scenario.submission.submit(AUTHOR, draft.draft_id, draft.revision_id)
    assert isinstance(receipt, ManagedConnectorReceipt)
    setup = create_sdk_setup(scenario.database, scenario.http, clock=utc_now)
    result = await setup.prepare(PrepareSetup(
        receipt.connector_id, receipt.revision_id,
        (HttpTargetProposal("tracker", _PUBLIC.origin, "none", "configure"),), uuid4(), SAVED_VALUES,
    ))
    assert isinstance(result, WaitingForUser)
    return result


@pytest_asyncio.fixture
async def approved(scenario: RevisionApplyScenario, review: WaitingForUser) -> WaitingForUser:
    async def valid(connector_id: UUID, revision_id: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        return ConnectorConfigurationCheckResult(valid=(
            connector_id == review.connector_id and revision_id == review.active_revision_id and settings.values == SAVED_VALUES
        ))

    setup = create_sdk_setup(scenario.database, scenario.http, clock=utc_now)
    result = await setup.approve(review.setup_id, http_approvals({"tracker": _PUBLIC}), SAVED_VALUES, valid, guard=allow_commit)
    assert isinstance(result, Ready)
    return review


async def test_publish_setup_rechecks_configuration_and_requires_the_expected_pin_even_on_retry(
    administration: ManagedSdkAdministration, scenario: RevisionApplyScenario, approved: WaitingForUser,
) -> None:
    await administration.publish_setup(approved.connector_id, approved.setup_id, approved.active_revision_id)
    assert scenario.runtime.checked == [SAVED_VALUES]
    assert (await administration.runtime_state(approved.connector_id)).published
    with pytest.raises(SdkRuntimeConflict) as conflict:
        await administration.publish_setup(approved.connector_id, approved.setup_id, uuid4())
    assert conflict.value.reason == "unchecked"


async def test_pending_setup_cannot_publish_an_independently_configured_connector(
    administration: ManagedSdkAdministration, scenario: RevisionApplyScenario, review: WaitingForUser,
) -> None:
    await save_settings(scenario.database, review.connector_id, SAVED_VALUES)
    await put_binding(scenario.database, scenario.http, SdkHttpAuthenticationKey(review.connector_id, review.active_revision_id, "tracker"), _PUBLIC)
    with pytest.raises(SdkRuntimeConflict) as conflict:
        await administration.publish_setup(review.connector_id, review.setup_id, review.active_revision_id)
    assert conflict.value.reason == "unchecked"
    assert not (await administration.runtime_state(review.connector_id)).published
    await administration.publish(review.connector_id)
    assert (await administration.runtime_state(review.connector_id)).published


async def test_changing_and_restoring_settings_invalidates_publication_before_runtime_check(
    administration: ManagedSdkAdministration, scenario: RevisionApplyScenario, approved: WaitingForUser,
) -> None:
    await save_settings(scenario.database, approved.connector_id, {"workspace": "intervening"})
    await save_settings(scenario.database, approved.connector_id, SAVED_VALUES)
    with pytest.raises(SdkRuntimeConflict) as conflict:
        await administration.publish_setup(approved.connector_id, approved.setup_id, approved.active_revision_id)
    assert conflict.value.reason == "unchecked"
    assert not scenario.runtime.checked
    assert not (await administration.runtime_state(approved.connector_id)).published


async def test_expired_review_cannot_republish_after_unpublication(
    administration: ManagedSdkAdministration, scenario: RevisionApplyScenario, approved: WaitingForUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def expired() -> datetime:
        return approved.expires_at

    await administration.publish_setup(approved.connector_id, approved.setup_id, approved.active_revision_id)
    await administration.unpublish(approved.connector_id)
    monkeypatch.setattr("umbod.core.connectors.sdk.setup.service.utc_now", expired)
    with pytest.raises(SdkRuntimeConflict):
        await administration.publish_setup(approved.connector_id, approved.setup_id, approved.active_revision_id)
    assert scenario.runtime.checked == [SAVED_VALUES]
    assert not (await administration.runtime_state(approved.connector_id)).published


async def test_settings_only_receipt_rejects_replaced_existing_binding(
    administration: ManagedSdkAdministration, scenario: RevisionApplyScenario, approved: WaitingForUser,
) -> None:
    async def valid(connector_id: UUID, revision_id: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        return ConnectorConfigurationCheckResult(valid=(
            connector_id == approved.connector_id and revision_id == approved.active_revision_id and settings.values == SAVED_VALUES
        ))

    setup = create_sdk_setup(scenario.database, scenario.http, clock=utc_now)
    settings = await setup.prepare(PrepareSetup(
        approved.connector_id, approved.active_revision_id, (), uuid4(), SAVED_VALUES,
    ))
    assert isinstance(settings, WaitingForUser)
    assert isinstance(await setup.approve(settings.setup_id, {}, SAVED_VALUES, valid, guard=allow_commit), Ready)
    await put_binding(scenario.database, scenario.http, SdkHttpAuthenticationKey(approved.connector_id, approved.active_revision_id, "tracker"), _PUBLIC)
    with pytest.raises(SdkRuntimeConflict):
        await administration.publish_setup(settings.connector_id, settings.setup_id, settings.active_revision_id)
    assert not scenario.runtime.checked


async def test_replacing_binding_during_runtime_check_blocks_publication(
    administration: ManagedSdkAdministration, scenario: RevisionApplyScenario, approved: WaitingForUser,
) -> None:
    async def replace_binding() -> None:
        await put_binding(scenario.database, scenario.http, SdkHttpAuthenticationKey(approved.connector_id, approved.active_revision_id, "tracker"), _PUBLIC)

    scenario.runtime.after_check = replace_binding
    with pytest.raises(SdkRuntimeConflict) as conflict:
        await administration.publish_setup(approved.connector_id, approved.setup_id, approved.active_revision_id)
    assert conflict.value.reason == "unchecked"
    state = await administration.runtime_state(approved.connector_id)
    assert state.ready and not state.published
