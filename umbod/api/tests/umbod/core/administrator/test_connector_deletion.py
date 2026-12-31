from unittest.mock import AsyncMock

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.system_settings import read_raw_settings, save_raw_settings
from tests.support.personal_runtime_cases import create_runtime_case, install_authorization
from tests.support.downstream_mcp_aggregates import command, database_harness
from tests.support.sdk_revision_application import RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.capabilities.descriptions import (
    ConnectorCapabilityDescriptionKey, SetCapabilityDescriptionOverride, SystemCapabilityDescription,
)
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation import (
    ConnectorInvocationPolicyKey, ConnectorInvocationPolicyUpdate, DatabaseConnectorInvocationPolicyStore,
    compare_and_set_invocation_policies,
)
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.administrator.connectors.deletion import ConnectorDeletion, DeletionRejected, PreparedConnectorDeletion
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, CredentialFound, CredentialMissing
from umbod.core.connectors.downstream_mcp.personal.connections.models import Authorized
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfigurationQuery, PersonalOAuthSettings, ReplacePersonalOAuthConfiguration,
)
from tests.support.connector_permissions import patch_group_permissions
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.permissions import ConnectorPermissionUpdate, NoopPermissionChangeNotifier
from umbod.core.permissions.domain import ConnectorPermissionPatch, ConnectorPermissionPatchFailure
from umbod.core.permissions.factories import create_existing_group_permission_patcher, create_group_permission_store
from umbod.core.permissions.ports import ConnectorCapabilityPermissionCatalog
from umbod.core.persistence import Database, TransactionMode


async def _delete(database: Database, target: PreparedConnectorDeletion) -> PreparedConnectorDeletion | DeletionRejected:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        return await ConnectorDeletion.delete_in_session(session, target)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["recreate", "publication", "activation", "none"])
async def test_commit_revalidates_exact_deletion_snapshot_and_emits_only_on_success(change: str) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        harness = await database_harness(runtime.database, lambda phase: None)
        service = ConnectorDeletion(runtime.database)
        await harness.unit_of_work.create(command())
        target = await service.prepare("downstream_mcp", "alpha")
        assert isinstance(target, PreparedConnectorDeletion)
        assert "secret-token" not in target.model_dump_json()
        assert "example.test" not in target.model_dump_json()
        if change == "recreate":
            assert await _delete(runtime.database, target) == target
            await harness.unit_of_work.create(command())
        elif change == "publication":
            await harness.publishing.publish_connector("alpha")
        elif change == "activation":
            await harness.activations.set_status(
                CapabilityRef("downstream_mcp", "alpha", "tool", "search"), ActivationStatus.ENABLED,
            )
        before = len(await harness.events.list_after(0, 100))
        result = await _delete(runtime.database, target)
        credentials = await harness.credentials.get(ConnectorIdQuery(connector_id="alpha"))
        after = len(await harness.events.list_after(0, 100))
        if change == "none":
            assert result == target
            assert isinstance(credentials, CredentialMissing)
            assert after == before + 1
            assert await _delete(runtime.database, target) == DeletionRejected.MISSING
        else:
            assert result == DeletionRejected.CHANGED
            assert isinstance(credentials, CredentialFound)
            assert after == before
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["configuration", "connection"])
async def test_personal_deletion_does_not_remove_new_authorizations_or_settings(change: str) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        group = await register_group_instance(runtime.database, "team")
        case = await create_runtime_case(runtime.database)
        await patch_group_permissions(runtime.database, group, ConnectorPermissionPatch(
            (ConnectorPermissionUpdate("personal", "disabled"),), (),
        ))
        service = ConnectorDeletion(runtime.database)
        target = await service.prepare("downstream_mcp", "personal")
        assert isinstance(target, PreparedConnectorDeletion)
        assert "owner" not in target.model_dump_json()
        if change == "connection":
            await install_authorization(case, Authorized(authorization="private-replacement"))
        else:
            configurations = case.bundle.personal_oauth_configurations
            current = await configurations.get(PersonalOAuthConfigurationQuery(connector_id="personal"))
            await configurations.replace(ReplacePersonalOAuthConfiguration(
                connector_id="personal", expected_revision=current.policy.revision,
                settings=PersonalOAuthSettings(requested_scopes=("changed",), client=current.policy.client),
            ))
        assert await _delete(runtime.database, target) == DeletionRejected.CHANGED
        assert isinstance(await service.prepare("downstream_mcp", "personal"), PreparedConnectorDeletion)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("recreate", [True, False])
async def test_grant_validated_before_deletion_cannot_commit_afterward(recreate: bool) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        harness = await database_harness(runtime.database, lambda phase: None)
        await harness.unit_of_work.create(command())
        store = await create_group_permission_store(runtime.database)
        group = await register_group_instance(runtime.database, "team")
        service = ConnectorDeletion(runtime.database)

        async def delete_after_lookup(connector_id: str) -> bool:
            target = await service.prepare("downstream_mcp", connector_id)
            assert isinstance(target, PreparedConnectorDeletion)
            assert await _delete(runtime.database, target) == target
            if recreate:
                await harness.unit_of_work.create(command())
            return True

        catalog = AsyncMock(spec=ConnectorCapabilityPermissionCatalog)
        catalog.has_connector.side_effect = delete_after_lookup
        grants = (ConnectorPermissionUpdate("alpha", "enabled"),)
        patcher = create_existing_group_permission_patcher(runtime.database, catalog, NoopPermissionChangeNotifier())
        result = await patcher.patch_existing_group(group, ConnectorPermissionPatch(grants, ()))
        assert result == ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
        catalog.has_connector.assert_awaited_once_with("alpha")
        assert not (await store.list_group_permissions("team")).connector_ids
    finally:
        await runtime.shutdown()


async def _abort_deletion(database: Database, target: PreparedConnectorDeletion) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await ConnectorDeletion.delete_in_session(session, target) == target
        raise RuntimeError("abort")


@pytest.mark.asyncio
async def test_deletion_purges_only_that_provider_across_kinds_and_rolls_back() -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        harness = await database_harness(database, lambda phase: None)
        await harness.unit_of_work.create(command())
        receipt, _, _ = await prepare_apply_scenario(RevisionApplyScenario(database, RevisionTestRuntime()))
        sdk_id = sdk_permission_id(receipt.connector_id)
        keys = {"connector:alpha": "direct", f"connector:{sdk_id}": "deferred"}
        choices = {kind: {"a" * 32: keys} for kind in ("agent", "worker")}
        await save_raw_settings(database, {"target_exposure": choices})
        service = ConnectorDeletion(database)
        for kind, connector_id in (("downstream_mcp", "alpha"), ("sdk", sdk_id)):
            target = await service.prepare(kind, connector_id)
            assert isinstance(target, PreparedConnectorDeletion)
            before = await harness.events.list_after(0, 100)
            with pytest.raises(RuntimeError, match="abort"):
                await _abort_deletion(database, target)
            assert await read_raw_settings(database) == [{"target_exposure": choices}]
            assert await harness.events.list_after(0, 100) == before
            assert await _delete(database, target) == target
            del keys[f"connector:{connector_id}"]
            assert await read_raw_settings(database) == ([{"target_exposure": choices}] if keys else [])
        await harness.unit_of_work.create(command())
        assert await read_raw_settings(database) == []
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_sdk_deletion_removes_publication_history_activation_policy_and_description() -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        receipt, _, _ = await prepare_apply_scenario(RevisionApplyScenario(database, RevisionTestRuntime()))
        permission_id = sdk_permission_id(receipt.connector_id)
        publication = await create_connector_publishing_store(database)
        assert await publication.was_previously_published(permission_id)
        activation = await create_capability_activation_store(database)
        assert await activation.get_status(CapabilityRef("sdk", permission_id, "tool", "greet")) == ActivationStatus.ENABLED
        policy = DatabaseConnectorInvocationPolicyStore(database)
        policy_key = ConnectorInvocationPolicyKey("sdk", permission_id, "greet")
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await compare_and_set_invocation_policies(session, (ConnectorInvocationPolicyUpdate(policy_key, "ask", 0),))
        assert await policy.get(policy_key) is not None
        override = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
        key = ConnectorCapabilityDescriptionKey(kind="sdk", connector_id=permission_id)
        await override.set(SetCapabilityDescriptionOverride(key=key, description="Curated", expected_revision=0))
        assert (await override.get(key)).revision == 1

        target = await ConnectorDeletion(database).prepare("sdk", permission_id)
        assert isinstance(target, PreparedConnectorDeletion)
        assert await _delete(database, target) == target

        assert not await publication.was_previously_published(permission_id)
        assert await activation.get_connector_statuses("sdk", permission_id, "tool") == {}
        assert await policy.get(policy_key) is None
        assert await override.get(key) == SystemCapabilityDescription(key=key, revision=0)
    finally:
        await runtime.shutdown()
