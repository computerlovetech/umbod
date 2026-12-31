from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Never
from uuid import UUID

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.support.groups import delete_group
from tests.support.messaging import reject_database_event_appends
from tests.support.sdk_revision_application import (
    AUTHOR, BASELINE_SOURCE, CANDIDATE_SOURCE, EDITOR, RevisionApplyScenario, RevisionTestRuntime, mixed_revision, prepare_apply_scenario,
)
from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.administrator.access import AdministratorAccess, AdministratorAccessDenied
from umbod.core.administrator.connector_configuration.capabilities import CapabilityManagement
from umbod.core.administrator.connector_configuration.capability_catalog import CapabilityCatalog
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.managed import ManagedConfiguration, ManagedConfigurationState
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal, ConnectorDesiredState
from umbod.core.administrator.connector_configuration.results import ConfigurationRejected
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed.administration import ManagedSdkAdministration, SdkRuntimeUnavailable
from umbod.core.connectors.sdk.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.sdk.managed.catalog import SdkConnectorCatalog
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration
from umbod.core.connectors.sdk.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.groups.models import GroupInstance
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.core.messaging import DatabaseEventStream
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.stores.schema import CAPABILITY_PERMISSION_TABLE, CAPABILITY_PERMISSION_TARGET_KIND
from umbod.core.persistence import AllFields, Database, DatabaseSession, Equals, Query, TransactionMode, Unordered
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings.provider_exposure import ExposureStore
from umbod.core.tool_exposure import ExposureDefaults
from umbod.infrastructure.persistence.postgresql.schema_preparation import migrate_postgresql_schema


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def database(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Database]:
    if request.param == "sqlite":
        runtime = await prepared_sqlite_runtime(tmp_path / "groups.sqlite")
        try:
            yield runtime.database
        finally:
            await runtime.shutdown()
    else:
        async with postgresql_namespace() as namespace, namespace.open_database() as database:
            await migrate_postgresql_schema(database, namespace.schema)
            yield database


class _Installed:
    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {package.directories[0]: BASELINE_SOURCE}


class _Notifications:
    def __init__(self) -> None:
        self.count = 0

    def permissions_changed(self) -> bool:
        self.count += 1
        return True


def _unused() -> Never:
    raise AssertionError("Unexpected provider")


def _admin() -> AdministratorPrincipal:
    return AdministratorPrincipal(memberships=("admin",))


async def _management(scenario: RevisionApplyScenario, notifications: _Notifications) -> ManagedConfiguration:
    database = scenario.database
    catalog = CapabilityCatalog(
        downstream=_unused, sdk=SdkConnectorCatalog(scenario.catalog),
        sdk_description=DatabaseManagedCapabilityDescriptionReader(database).read,
        activations=await create_capability_activation_store(database), policies=DatabaseConnectorInvocationPolicyStore(database),
    )
    descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    defaults = ExposureDefaults()

    async def sdk() -> ManagedSdkAdministration:
        return await create_managed_sdk_administration(database, scenario.runtime, scenario.http, supported_deployment=True)

    capabilities = CapabilityManagement(
        catalog, descriptions, CapabilityMutation(database, descriptions, defaults),
        await create_connector_publishing_store(database), sdk, ExposureStore(database, defaults),
    )
    return ManagedConfiguration(
        database, capabilities, await create_group_permission_store(database), notifications, AdministratorAccess("admin"), _admin,
    )


def _grant(
    identifier: UUID, group: GroupInstance, status: str, *, key: str = "greet", expose: bool = False,
) -> dict[str, object]:
    connector_id = sdk_permission_id(identifier)
    patch = {
        "operation": "patch_connectors",
        "capabilities": [{
            "connector_id": connector_id, "capability_kind": "tool", "capability_key": key, "permission_status": status,
        }],
    }
    if expose:
        patch["exposures"] = [{"connector_id": connector_id, "expected_revision": 0, "mode": "deferred"}]
    return {"operation": "patch_group_grant", **group.model_dump(), "patch": patch}


def _desired(*operations: dict[str, object]) -> ConnectorDesiredState:
    return ConnectorDesiredState.model_validate({"operations": operations})


async def _grants(database: Database) -> dict[str, str]:
    async with database.read_session() as session:
        rows = await session.find_many(
            CAPABILITY_PERMISSION_TABLE,
            Query(Equals(CAPABILITY_PERMISSION_TARGET_KIND, "group"), AllFields(), Unordered()),
        )
    return {row.target_id: row.grant_id for row in rows}


_ASK = {
    "operation": "set_capability_invocation_policy", "capability_kind": "tool", "capability_key": "greet",
    "mode": "ask", "expected_revision": 0,
}
_DISABLE = {
    "operation": "set_capability_activation", "capability_kind": "tool",
    "capability_key": "greet", "activation_status": "disabled",
}
_DESCRIPTION = {"operation": "set_capability_description", "description": "Review", "expected_revision": 0}


async def _submit(scenario: RevisionApplyScenario, installed: bool) -> UUID:
    if installed:
        package = InstalledPackage("example-tools", "/data/example_tools-1.dist-info", ("greeter",))
        result = await reconcile_installed(scenario.database, InstalledSelection(1, (package,)), scenario.runtime, _Installed())
        assert result is ReconcileResult.APPLIED
        connector, = await scenario.catalog.list_connectors()
        return connector.connector_id
    draft = await scenario.drafts.create(AUTHOR, BASELINE_SOURCE)
    receipt = await scenario.submission.submit(AUTHOR, draft.draft_id, draft.revision_id)
    assert isinstance(receipt, ManagedConnectorReceipt)
    return receipt.connector_id


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", [False, True])
async def test_exact_staging_preserves_grant_incarnation_and_upload_ask(database: Database, installed: bool) -> None:
    runtime = RevisionTestRuntime()
    runtime.manifests[BASELINE_SOURCE] = mixed_revision(runtime.manifests[BASELINE_SOURCE])
    scenario = RevisionApplyScenario(database, runtime)
    identifier = await _submit(scenario, installed)
    group = await register_group_instance(database, "first")
    notifications = _Notifications()
    management = await _management(scenario, notifications)
    grant = _grant(identifier, group, "enabled")
    before_rejection = await management.read(identifier)
    rejected = await management.update(identifier, _desired(_grant(identifier, group, "enabled", expose=True), _ASK))
    assert await management.read(identifier) == before_rejection
    assert notifications.count == 0
    assert isinstance(rejected, ConfigurationRejected) and rejected.error.code == "direct_tools_required"
    assert not await _grants(database)
    state = await management.update(identifier, _desired(grant, _ASK))
    assert isinstance(state, ManagedConfigurationState)
    assert not state.status.published and not state.status.ready
    tool = next(tool for tool in state.capabilities.tools if tool.name == "greet")
    assert tool.activation_status == "disabled" and tool.invocation_mode == "ask"
    assignments, = state.group_permissions
    assert [(item.capability_kind, item.capability_key) for item in assignments.capabilities if item.status == "enabled"] == [
        ("tool", "greet"),
    ]
    grants = await _grants(database)
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)
    assert await management.update(identifier, _desired(grant)) == state
    assert await _grants(database) == grants
    assert await events.list_after(0, 100) == before
    assert notifications.count == 1
    await management.update(identifier, _desired(_grant(identifier, group, "disabled")))
    assert not await _grants(database)
    assert await management.update(identifier, _desired(grant)) == state
    assert (await _grants(database))["first"] != grants["first"]
    assert notifications.count == 3


@dataclass(frozen=True)
class _Batch:
    identifier: UUID
    management: ManagedConfiguration
    notifications: _Notifications
    first: GroupInstance
    last: GroupInstance

    def desired(self) -> ConnectorDesiredState:
        return _desired(
            _DISABLE, _ASK, _DESCRIPTION,
            _grant(self.identifier, self.first, "enabled", expose=True),
            _grant(self.identifier, self.last, "enabled", expose=True),
        )


@pytest_asyncio.fixture
async def batch(database: Database) -> _Batch:
    scenario = RevisionApplyScenario(database, RevisionTestRuntime())
    scenario.runtime.manifests[CANDIDATE_SOURCE] = mixed_revision(scenario.runtime.manifests[CANDIDATE_SOURCE])
    receipt, _, _ = await prepare_apply_scenario(scenario)
    notifications = _Notifications()
    return _Batch(
        receipt.connector_id, await _management(scenario, notifications), notifications,
        await register_group_instance(database, "first"), await register_group_instance(database, "last"),
    )


@pytest.mark.asyncio
async def test_permission_event_failure_rolls_back_all_controls(
    database: Database, batch: _Batch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = await batch.management.read(batch.identifier)
    events = DatabaseEventStream(database)
    previous = await events.list_after(0, 100)
    reject_database_event_appends(database, monkeypatch, event_types=("mcp.group_permission.changed",))
    with pytest.raises(SdkRuntimeUnavailable):
        await batch.management.update(batch.identifier, batch.desired())
    assert await batch.management.read(batch.identifier) == before
    assert await events.list_after(0, 100) == previous
    assert not await _grants(database)
    assert batch.notifications.count == 0


@pytest.mark.asyncio
async def test_unauthorized_request_does_not_disclose_a_missing_registration(database: Database, batch: _Batch) -> None:
    denied = replace(batch.management, current_principal=lambda: AdministratorPrincipal(memberships=()))
    await delete_group(database, batch.last.group_id)
    before = await batch.management.read(batch.identifier)
    events = DatabaseEventStream(database)
    previous = await events.list_after(0, 100)
    with pytest.raises(AdministratorAccessDenied):
        await denied.update(batch.identifier, batch.desired())
    assert await batch.management.read(batch.identifier) == before
    assert await events.list_after(0, 100) == previous
    assert batch.notifications.count == 0


@pytest.mark.asyncio
async def test_lost_authority_before_commit_rolls_back_both_groups(database: Database, batch: _Batch) -> None:
    principals = iter((_admin(), _admin(), AdministratorPrincipal(memberships=())))
    management = replace(batch.management, current_principal=principals.__next__)
    before = await management.read(batch.identifier)
    previous = await DatabaseEventStream(database).list_after(0, 100)
    with pytest.raises(AdministratorAccessDenied):
        await management.update(batch.identifier, batch.desired())
    assert await management.read(batch.identifier) == before
    assert await DatabaseEventStream(database).list_after(0, 100) == previous
    assert not await _grants(database)
    assert batch.notifications.count == 0


def _before_write(database: Database, monkeypatch: pytest.MonkeyPatch, change: Callable[[], Awaitable[None]]) -> None:
    transaction = database.session

    @asynccontextmanager
    async def intercept(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        if mode == TransactionMode.SERIALIZED_WRITE:
            monkeypatch.setattr(database, "session", transaction)
            await change()
        async with transaction(mode=mode) as session:
            yield session

    monkeypatch.setattr(database, "session", intercept)


@pytest.mark.asyncio
async def test_concurrent_exposure_winner_survives_stale_configuration(
    database: Database, batch: _Batch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    winner = _desired(_grant(batch.identifier, batch.first, "disabled", expose=True))
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)

    async def change_exposure() -> None:
        assert isinstance(await batch.management.update(batch.identifier, winner), ManagedConfigurationState)

    _before_write(database, monkeypatch, change_exposure)
    desired = _desired(_ASK, _DESCRIPTION, _grant(batch.identifier, batch.last, "enabled", expose=True))
    result = await batch.management.update(batch.identifier, desired)
    assert isinstance(result, ConfigurationRejected)
    assert result.error.code == "tool_exposure_revision_conflict"
    current = await batch.management.read(batch.identifier)
    assert current.capabilities.exposure.revision == 1
    assert set(current.capabilities.exposure.policy.groups) == {"first"}
    assert current.capabilities.override.revision == 0
    assert not await _grants(database)
    assert batch.notifications.count == 1
    assert [entry.event.event_type for entry in (await events.list_after(0, 100))[len(before):]] == ["mcp.provider_exposure.changed"]


@pytest.mark.asyncio
async def test_combined_edit_cannot_overwrite_a_reactivated_tool(
    database: Database, batch: _Batch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    activations = await create_capability_activation_store(database)
    tool = CapabilityRef("sdk", sdk_permission_id(batch.identifier), "tool", "greet")
    await activations.set_status(tool, ActivationStatus.ENABLED)

    async def reactivate() -> None:
        await activations.set_status(tool, ActivationStatus.DISABLED)
        await activations.set_status(tool, ActivationStatus.ENABLED)

    _before_write(database, monkeypatch, reactivate)
    desired = _desired(_DISABLE, _grant(batch.identifier, batch.first, "enabled"))
    result = await batch.management.update(batch.identifier, desired)
    assert isinstance(result, ConfigurationRejected) and result.error.code == "revision_conflict"
    assert await activations.get_status(tool) == ActivationStatus.ENABLED
    assert not await _grants(database)
    assert batch.notifications.count == 0


@pytest.mark.asyncio
async def test_grant_only_rechecks_publication_even_after_a_round_trip(
    database: Database, batch: _Batch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = sdk_permission_id(batch.identifier)

    async def republish() -> None:
        publishing = await create_connector_publishing_store(database)
        await publishing.unpublish_connector(identity)
        await publishing.publish_connector(identity)

    _before_write(database, monkeypatch, republish)
    result = await batch.management.update(batch.identifier, _desired(_grant(batch.identifier, batch.first, "enabled")))
    assert isinstance(result, ConfigurationRejected)
    assert not await _grants(database)
    assert batch.notifications.count == 0


@pytest.mark.asyncio
async def test_recreated_last_group_rejects_the_whole_batch(
    database: Database, batch: _Batch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def recreate() -> None:
        await delete_group(database, batch.last.group_id)
        assert await register_group_instance(database, batch.last.group_id) != batch.last

    _before_write(database, monkeypatch, recreate)
    result = await batch.management.update(batch.identifier, batch.desired())
    assert isinstance(result, ConfigurationRejected)
    assert result.error.code == "group_instance_changed"
    state = await batch.management.read(batch.identifier)
    assert state.capabilities.override.revision == 0
    assert state.capabilities.exposure.revision == 0
    assert not await _grants(database)
    assert batch.notifications.count == 0


@pytest.mark.asyncio
async def test_grant_only_rejects_replaced_source_with_identical_inventory(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = RevisionTestRuntime()
    runtime.manifests[CANDIDATE_SOURCE] = runtime.manifests[BASELINE_SOURCE]
    scenario = RevisionApplyScenario(database, runtime)
    receipt, _, command = await prepare_apply_scenario(scenario)
    group = await register_group_instance(database, "team")
    notifications = _Notifications()
    management = await _management(scenario, notifications)

    async def switch() -> None:
        await scenario.application.apply(EDITOR, command)

    _before_write(database, monkeypatch, switch)
    result = await management.update(receipt.connector_id, _desired(_grant(receipt.connector_id, group, "enabled")))
    assert isinstance(result, ConfigurationRejected) and result.error.code == "revision_conflict"
    assert await scenario.catalog.read_active_revision_id(receipt.connector_id) == command.candidate_revision_id
    assert not await _grants(database)
    assert notifications.count == 0


@pytest.mark.asyncio
async def test_revocation_cannot_remove_a_concurrently_replaced_grant(
    database: Database, batch: _Batch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    grant = _desired(_grant(batch.identifier, batch.first, "enabled"))
    revoke = _desired(_grant(batch.identifier, batch.first, "disabled"))
    await batch.management.update(batch.identifier, grant)
    before = await _grants(database)

    async def replace_grant() -> None:
        await batch.management.update(batch.identifier, revoke)
        await batch.management.update(batch.identifier, grant)

    _before_write(database, monkeypatch, replace_grant)
    result = await batch.management.update(batch.identifier, revoke)
    assert isinstance(result, ConfigurationRejected) and result.error.code == "revision_conflict"
    assert (await _grants(database))["first"] != before["first"]
    assert batch.notifications.count == 3


@pytest.mark.asyncio
async def test_pending_only_addition_does_not_authorize_assignment(database: Database, batch: _Batch) -> None:
    grant = _grant(batch.identifier, batch.last, "enabled", key="import_data")
    result = await batch.management.update(batch.identifier, _desired(_ASK, _grant(batch.identifier, batch.first, "enabled"), grant))
    assert isinstance(result, ConfigurationRejected) and result.error.code == "capability_not_found"
    assert not await _grants(database)
    assert batch.notifications.count == 0
