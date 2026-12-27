from unittest.mock import AsyncMock

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.personal_runtime_cases import _create_runtime_case, install_authorization
from tests.support.downstream_mcp_aggregates import _command, _database_harness
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.administrator.connectors.deletion import ConnectorDeletion, DeletionRejected, PreparedConnectorDeletion
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, CredentialFound, CredentialMissing
from umbod.core.connectors.downstream_mcp.personal.connections.models import Authorized
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfigurationQuery, PersonalOAuthSettings, ReplacePersonalOAuthConfiguration,
)
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.permissions import (
    ConnectorPermissionUpdate, GroupPermissionManagementService, NoopPermissionChangeNotifier, UpdateGroupPermissionsRequest,
)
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
        harness = await _database_harness(runtime.database, lambda phase: None)
        service = ConnectorDeletion(runtime.database)
        await harness.unit_of_work.create(_command())
        target = await service.prepare("downstream_mcp", "alpha")
        assert isinstance(target, PreparedConnectorDeletion)
        assert "secret-token" not in target.model_dump_json()
        assert "example.test" not in target.model_dump_json()
        if change == "recreate":
            assert await _delete(runtime.database, target) == target
            await harness.unit_of_work.create(_command())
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
        case = await _create_runtime_case(runtime.database)
        store = await create_group_permission_store(runtime.database)
        await store.update_group_permissions(UpdateGroupPermissionsRequest(
            "team", (ConnectorPermissionUpdate("personal", "disabled"),), (),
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
@pytest.mark.parametrize("existing_group", [True, False])
@pytest.mark.parametrize("recreate", [True, False])
async def test_grant_validated_before_deletion_cannot_commit_afterward(existing_group: bool, recreate: bool) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        harness = await _database_harness(runtime.database, lambda phase: None)
        await harness.unit_of_work.create(_command())
        store = await create_group_permission_store(runtime.database)
        await store.update_group_permissions(UpdateGroupPermissionsRequest("team", (), ()))
        service = ConnectorDeletion(runtime.database)

        async def delete_after_lookup(connector_id: str) -> bool:
            target = await service.prepare("downstream_mcp", connector_id)
            assert isinstance(target, PreparedConnectorDeletion)
            assert await _delete(runtime.database, target) == target
            if recreate:
                await harness.unit_of_work.create(_command())
            return True

        catalog = AsyncMock(spec=ConnectorCapabilityPermissionCatalog)
        catalog.has_connector.side_effect = delete_after_lookup
        grants = (ConnectorPermissionUpdate("alpha", "enabled"),)
        if existing_group:
            async with runtime.database.read_session() as session:
                group = await read_group_instance(session, "team")
            assert group is not None
            patcher = create_existing_group_permission_patcher(runtime.database, catalog, NoopPermissionChangeNotifier(), frozenset())
            result = await patcher.patch_existing_group(group, ConnectorPermissionPatch(grants, ()))
            assert result == ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
        else:
            management = GroupPermissionManagementService(store, catalog, NoopPermissionChangeNotifier())
            outcome = await management.update_group_permissions(UpdateGroupPermissionsRequest("team", grants, ()))
            assert outcome.status == "rejected"
        catalog.has_connector.assert_awaited_once_with("alpha")
        assert not (await store.list_group_permissions("team")).connector_ids
    finally:
        await runtime.shutdown()
