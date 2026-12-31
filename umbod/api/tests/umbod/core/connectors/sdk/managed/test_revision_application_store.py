from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.sdk_configuration import save_settings
from tests.support.sdk_revision_application import (
    BASELINE_SOURCE, CANDIDATE_SOURCE, EDITOR, SAVED_VALUES, RevisionApplyScenario, RevisionTestRuntime,
    mixed_revision, prepare_apply_scenario,
)
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.connectors.sdk.drafts import DraftReceipt, DraftRevisionNotFound
from umbod.core.connectors.sdk.installed.models import (
    InstalledOrigin, InstalledPackage, InstalledSelection, ReconcileResult,
)
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision, RevisionDependencies
from umbod.core.connectors.sdk.managed.http_revision_store import HttpRevisionStrategy
from umbod.core.connectors.sdk.managed.revision_application import (
    SdkRevisionApplication, RevisionApplyError, RevisionApplyErrorCode,
)
from umbod.core.connectors.sdk.managed.revision_application_store import DatabaseRevisionReviewStore
from umbod.core.connectors.sdk.managed.revision_inspection import managed_revision_inspection
from umbod.core.connectors.sdk.managed.revision_review import (
    CandidateAvailability, SdkRevisionReview, SdkRevisionStatus, RevisionDisposition,
)
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyUpdate
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID, CAPABILITY_PERMISSION_TABLE, CONNECTOR_CAPABILITY_PROJECTION, CapabilityPermissionRecord,
)
from umbod.core.persistence import (
    Database, DatabaseSession, Equals, InsertCommand, PersistenceOperationError, Query, TransactionMode, Unordered,
)
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings.models import UpdateSdkConnectorSettings
from umbod.core.system_settings.store import DatabaseSystemSettingsStore

pytestmark = pytest.mark.asyncio

_PACKAGE = InstalledPackage("example-tools", "/data/example_tools-1.dist-info", ("greeter",))


@dataclass(frozen=True)
class _Reader:
    source: str

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {package.directories[0]: self.source} if self.source else {}


async def _disabled() -> bool:
    return False


@pytest_asyncio.fixture
async def scenario() -> AsyncIterator[RevisionApplyScenario]:
    persistence = await prepared_inmemory_runtime()
    try:
        fixture = RevisionApplyScenario(persistence.database, RevisionTestRuntime())
        inspection = managed_revision_inspection(fixture.database, fixture.validation)
        fixture.application = SdkRevisionApplication(fixture.store, inspection, fixture.runtime)
        yield fixture
    finally:
        await persistence.shutdown()


async def _deliver(scenario: RevisionApplyScenario, generation: int, source: str) -> None:
    selection = InstalledSelection(generation, () if source == "omit" else (_PACKAGE,))
    result = await reconcile_installed(scenario.database, selection, scenario.runtime, _Reader(source))
    assert result == ReconcileResult.APPLIED


def _reviews(scenario: RevisionApplyScenario) -> DatabaseRevisionReviewStore[ApplySdkRevision, RevisionDependencies]:
    return DatabaseRevisionReviewStore(scenario.database, HttpRevisionStrategy(scenario.http))


def _review(scenario: RevisionApplyScenario) -> SdkRevisionReview[ApplySdkRevision, RevisionDependencies]:
    return SdkRevisionReview(
        _reviews(scenario), managed_revision_inspection(scenario.database, scenario.validation), _disabled,
    )


async def _status(scenario: RevisionApplyScenario, connector_id: UUID) -> SdkRevisionStatus:
    return await _reviews(scenario).read_status(connector_id, authoring_enabled=False)


@pytest_asyncio.fixture
async def pending(scenario: RevisionApplyScenario) -> ApplySdkRevision:
    await DatabaseSystemSettingsStore(scenario.database).update(UpdateSdkConnectorSettings(sdk_connectors_enabled=False))
    await _deliver(scenario, 1, BASELINE_SOURCE)
    await _deliver(scenario, 2, CANDIDATE_SOURCE)
    connector, = await scenario.catalog.list_connectors()
    status = await _status(scenario, connector.connector_id)
    assert isinstance(status.candidate, UUID)
    return ApplySdkRevision(connector.connector_id, status.candidate, status.active_revision_id)


@pytest_asyncio.fixture
async def published(scenario: RevisionApplyScenario, pending: ApplySdkRevision) -> ApplySdkRevision:
    await save_settings(scenario.database, pending.connector_id, SAVED_VALUES)
    publishing = await create_connector_publishing_store(scenario.database)
    await publishing.publish_connector(sdk_permission_id(pending.connector_id))
    return pending


@pytest.mark.parametrize("origin", ["installed", "mcp"])
async def test_only_retained_identities_keep_activation_and_grants(
    scenario: RevisionApplyScenario, origin: Literal["installed", "mcp"],
) -> None:
    candidate = mixed_revision(scenario.runtime.manifests[CANDIDATE_SOURCE])
    scenario.runtime.manifests[CANDIDATE_SOURCE] = candidate
    if origin == "installed":
        await _deliver(scenario, 1, BASELINE_SOURCE)
        await _deliver(scenario, 2, CANDIDATE_SOURCE)
        connector, = await scenario.catalog.list_connectors()
        status = await _status(scenario, connector.connector_id)
        assert isinstance(status.candidate, UUID)
        command = ApplySdkRevision(connector.connector_id, status.candidate, status.active_revision_id)
        await save_settings(scenario.database, connector.connector_id, SAVED_VALUES)
        publishing = await create_connector_publishing_store(scenario.database)
        await publishing.publish_connector(sdk_permission_id(connector.connector_id))
    else:
        _, _, command = await prepare_apply_scenario(scenario)
    identifier = sdk_permission_id(command.connector_id)
    retained = CapabilityRef("sdk", identifier, "tool", "greet")
    additions = (
        CapabilityRef("sdk", identifier, "prompt", "greet"),
        CapabilityRef("sdk", identifier, "resource", "docs://library"),
        CapabilityRef("sdk", identifier, "resource_template", "docs://library/{item}"),
        CapabilityRef("sdk", identifier, "tool", "import_data"),
    )
    activation = await create_capability_activation_store(scenario.database)
    for ref in (retained, *additions):
        await activation.set_status(ref, ActivationStatus.ENABLED)
        async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.insert(CAPABILITY_PERMISSION_TABLE, InsertCommand(row=CapabilityPermissionRecord(
                grant_id=uuid4().hex, target_kind="group", target_id="members", connector_id=identifier, capability_kind=ref.capability_kind,
                capability_key=ref.capability_key,
            )))

    await scenario.application.apply(EDITOR, command)

    current = await scenario.store.read_snapshot(command.connector_id)
    assert current.catalog.capabilities.direct_only
    assert current.catalog.capabilities.prompts == candidate.prompts
    assert current.catalog.capabilities.resources == candidate.resources
    assert await activation.get_status(retained) == ActivationStatus.ENABLED
    for ref in additions:
        assert await activation.get_status(ref) == ActivationStatus.DISABLED
    async with scenario.database.read_session() as session:
        grants = await session.find_many(CAPABILITY_PERMISSION_TABLE, Query(
            Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, identifier), CONNECTOR_CAPABILITY_PROJECTION, Unordered(),
        ))
    assert [(grant.capability_kind, grant.capability_key) for grant in grants] == [("tool", "greet")]


async def test_unpublished_delivery_exposes_pending_pair_but_cannot_switch(
    scenario: RevisionApplyScenario, pending: ApplySdkRevision,
) -> None:
    status = await _status(scenario, pending.connector_id)
    assert not status.published and not status.authoring_enabled and status.revision_enabled
    assert isinstance(status.origin, InstalledOrigin)
    assert status.origin.status == "pending" and status.origin.generation == 2
    with pytest.raises(DraftRevisionNotFound):
        await scenario.drafts.read_revision(EDITOR, status.origin.draft_id, pending.candidate_revision_id)
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, pending)
    assert failure.value.code == RevisionApplyErrorCode.NOT_ELIGIBLE
    assert await _status(scenario, pending.connector_id) == status


async def test_review_without_authoring_leaves_pair_pending_until_exact_switch(
    scenario: RevisionApplyScenario, published: ApplySdkRevision,
) -> None:
    before = await _status(scenario, published.connector_id)
    report = await _review(scenario).inspect(EDITOR, published)
    assert report.disposition == RevisionDisposition.DIRECT
    assert await _status(scenario, published.connector_id) == before

    await scenario.application.apply(EDITOR, published)

    current = await _status(scenario, published.connector_id)
    assert current.active_revision_id == published.candidate_revision_id
    assert current.candidate is CandidateAvailability.NO_CANDIDATE
    assert isinstance(current.origin, InstalledOrigin) and current.origin.status == "current"
    await _deliver(scenario, 3, BASELINE_SOURCE)
    rollback = await _status(scenario, published.connector_id)
    assert rollback.active_revision_id == current.active_revision_id
    assert isinstance(rollback.candidate, UUID) and rollback.candidate != before.active_revision_id


@pytest.mark.parametrize("interruption", ["omit", "", BASELINE_SOURCE, "replacement"])
async def test_interrupted_delivery_during_check_cannot_switch_or_resurrect_approval(
    scenario: RevisionApplyScenario, published: ApplySdkRevision, interruption: str,
) -> None:
    scenario.runtime.manifests["replacement"] = scenario.runtime.manifests[CANDIDATE_SOURCE]

    async def interrupt() -> None:
        await _deliver(scenario, 3, interruption)

    await _review(scenario).inspect(EDITOR, published)
    scenario.runtime.after_check = interrupt
    with pytest.raises(RevisionApplyError):
        await scenario.application.apply(EDITOR, published)
    if interruption == "omit":
        with pytest.raises(RevisionApplyError):
            await _status(scenario, published.connector_id)
    await _deliver(scenario, 4, CANDIDATE_SOURCE)
    current = await _status(scenario, published.connector_id)
    assert current.active_revision_id == published.expected_active_revision_id
    assert isinstance(current.candidate, UUID) and current.candidate != published.candidate_revision_id
    with pytest.raises(RevisionApplyError):
        await scenario.application.apply(EDITOR, published)
    assert scenario.runtime.prepared == [CANDIDATE_SOURCE]


@pytest.mark.parametrize("damage", ["profile", "bytes"])
async def test_deployed_validation_and_receipt_are_required_before_comparison(
    scenario: RevisionApplyScenario, published: ApplySdkRevision, damage: Literal["profile", "bytes"],
    replace_source_bytes: Callable[[Database, DraftReceipt, str], Awaitable[None]],
) -> None:
    status = await _status(scenario, published.connector_id)
    assert isinstance(status.origin, InstalledOrigin) and isinstance(status.origin.candidate, DraftReceipt)
    if damage == "profile":
        scenario.runtime.profile_id = "another-profile"
    else:
        await replace_source_bytes(scenario.database, status.origin.candidate, "unverified")
    with pytest.raises(RevisionApplyError):
        await _review(scenario).inspect(EDITOR, published)
    with pytest.raises(RevisionApplyError):
        await scenario.application.apply(EDITOR, published)
    assert not scenario.runtime.prepared


async def test_settings_rotation_during_installed_validation_preserves_the_pending_candidate(
    scenario: RevisionApplyScenario, published: ApplySdkRevision,
) -> None:
    connector = published.connector_id
    before = await _status(scenario, connector)
    initial = await scenario.store.read_snapshot(connector)

    async def restore_settings() -> None:
        await save_settings(scenario.database, connector, {"workspace": "intervening"})
        await save_settings(scenario.database, connector, SAVED_VALUES)

    scenario.runtime.after_check = restore_settings
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, published)

    assert failure.value.code == RevisionApplyErrorCode.STATE_CHANGED
    assert await _status(scenario, connector) == before
    current = await scenario.store.read_snapshot(connector)
    assert current.publication_revision == initial.publication_revision
    assert current.configuration.values == initial.configuration.values
    assert current.configuration.generation != initial.configuration.generation


async def test_policy_changed_back_to_direct_during_preparation_invalidates_switch(
    scenario: RevisionApplyScenario, published: ApplySdkRevision,
) -> None:
    before = await _status(scenario, published.connector_id)
    policies = DatabaseConnectorInvocationPolicyStore(scenario.database)
    key = ConnectorInvocationPolicyKey("sdk", sdk_permission_id(published.connector_id), "disabled")

    async def toggle_policy() -> None:
        await policies.compare_and_set_batch((ConnectorInvocationPolicyUpdate(key, "ask", 0),))
        await policies.compare_and_set_batch((ConnectorInvocationPolicyUpdate(key, "direct", 1),))

    scenario.runtime.after_check = toggle_policy
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, published)

    assert failure.value.code == RevisionApplyErrorCode.STATE_CHANGED
    assert await _status(scenario, published.connector_id) == before


async def test_changing_validation_profile_during_preparation_keeps_approval_pending(
    scenario: RevisionApplyScenario, published: ApplySdkRevision,
) -> None:
    before = await _status(scenario, published.connector_id)

    async def change_profile() -> None:
        scenario.runtime.profile_id = "replacement"

    scenario.runtime.after_check = change_profile
    with pytest.raises(RevisionApplyError) as failure:
        await scenario.application.apply(EDITOR, published)

    assert failure.value.code == RevisionApplyErrorCode.STATE_CHANGED
    assert await _status(scenario, published.connector_id) == before


async def test_failed_switch_rolls_back_candidate_consumption_with_active_pin(
    scenario: RevisionApplyScenario, published: ApplySdkRevision, monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = await _status(scenario, published.connector_id)
    open_session = scenario.database.session

    @asynccontextmanager
    async def fail_before_commit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            yield session
            raise PersistenceOperationError("commit failed")

    with monkeypatch.context() as writes:
        writes.setattr(scenario.database, "session", fail_before_commit)
        with pytest.raises(RevisionApplyError) as failure:
            await scenario.application.apply(EDITOR, published)

    assert failure.value.code == RevisionApplyErrorCode.WRITE_UNCONFIRMED
    assert await _status(scenario, published.connector_id) == before
    result = await scenario.application.apply(EDITOR, published)
    assert result.active_revision_id == published.candidate_revision_id


async def test_managed_reader_preserves_shared_history_and_authoring_gate(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    await scenario.drafts.save_revision(EDITOR, original.draft_id, command.candidate_revision_id, "later")
    status = await _status(scenario, command.connector_id)
    assert not status.revision_enabled and status.candidate is CandidateAvailability.NO_CANDIDATE
    with pytest.raises(RevisionApplyError) as failure:
        await _review(scenario).inspect(EDITOR, command)
    assert failure.value.code == RevisionApplyErrorCode.DRAFTS_DISABLED
    result = await scenario.application.apply(EDITOR, command)
    assert result.active_revision_id == command.candidate_revision_id
