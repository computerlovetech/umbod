from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.capability_operations import activate
from tests.support.connector_grant_http import register_group, request_connector_grant_patch
from tests.support.connector_permissions import connector_permissions_from_assignments
from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp, SHARED_ICON_URL, discover_shared_tools
from tests.umbod.rest.user_catalogue.test_catalogue_query_budget import seed_shared_tools
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import AppPersistenceRuntime
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.settings import APISettings


DIFF_UPDATE_PERMISSION_CHANGE_METADATA: list[dict[str, str]] = [{'group_id': 'engineering', 'action': 'grant', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'get_default_response', 'capability_kind': 'tool', 'capability_key': 'get_default_response'}, {'group_id': 'engineering', 'action': 'grant', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'echo', 'capability_kind': 'tool', 'capability_key': 'echo'}, {'group_id': 'engineering', 'action': 'revoke', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'get_default_response', 'capability_kind': 'tool', 'capability_key': 'get_default_response'}]

class FastApiAdminMcpPermissionApi:

    def __init__(self, client: TestClient, runtime: PersistenceRuntime) -> None:
        self.client = client
        self.runtime = runtime

    def get_group(self, group_id: str) -> dict[str, object]:
        response = self.client.get('/api/admin/permissions/group-grants', params={'group_id': group_id})
        response.raise_for_status()
        permissions = connector_permissions_from_assignments(response.json())
        return {
            'group_id': permissions.group_id,
            'connector_ids': list(permissions.connector_ids),
            'capabilities': [asdict(capability) for capability in permissions.capabilities],
        }

    def grant_connector(self, group_id: str, connector_id: str) -> tuple[int, dict[str, object]]:
        return self.update_group(group_id, {'connectors': [{'connector_id': connector_id, 'permission_status': 'enabled'}], 'capabilities': []})

    def revoke_connector(self, group_id: str, connector_id: str) -> tuple[int, dict[str, object]]:
        return self.update_group(group_id, {'connectors': [{'connector_id': connector_id, 'permission_status': 'disabled'}], 'capabilities': []})

    def grant_tool(self, group_id: str, connector_id: str, operation_name: str) -> tuple[int, dict[str, object]]:
        return self.update_group(group_id, {'connectors': [], 'capabilities': [{'connector_id': connector_id, 'capability_kind': 'tool', 'capability_key': operation_name, 'permission_status': 'enabled'}]})

    def revoke_tool(self, group_id: str, connector_id: str, operation_name: str) -> tuple[int, dict[str, object]]:
        return self.update_group(group_id, {'connectors': [], 'capabilities': [{'connector_id': connector_id, 'capability_kind': 'tool', 'capability_key': operation_name, 'permission_status': 'disabled'}]})

    def update_group(self, group_id: str, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
        response = request_connector_grant_patch(self.client, group_id, payload)
        return (response.status_code, response.json() if response.content else {})

    def list_system_events(self, event_type: str) -> list[dict[str, object]]:
        response = self.client.get(f'/system/events?after_sequence=0&limit=100&event_type={event_type}')
        assert response.status_code == 200
        return response.json()

    def configure_test_connector(self) -> None:
        discover_shared_tools(self.client, self.runtime)

    def publish_test_connector(self) -> None:
        self.client.post('/api/admin/connectors/downstream_mcp/test/publish').raise_for_status()

@pytest.fixture
def unseeded_api() -> Iterator[FastApiAdminMcpPermissionApi]:
    with _create_api(create_inmemory_runtime()) as permission_api:
        yield permission_api

@pytest.fixture
def registered_group_api(unseeded_api: FastApiAdminMcpPermissionApi) -> FastApiAdminMcpPermissionApi:
    register_group(unseeded_api.client, 'engineering')
    return unseeded_api

@pytest.fixture
def api(registered_group_api: FastApiAdminMcpPermissionApi) -> FastApiAdminMcpPermissionApi:
    _provision_assignable_test_connector(registered_group_api)
    return registered_group_api

def test_openapi_exposes_canonical_group_and_permission_operations(unseeded_api: FastApiAdminMcpPermissionApi) -> None:
    response = unseeded_api.client.get('/api/admin/openapi.json')
    assert response.status_code == 200
    paths = response.json()['paths']
    assert set(paths['/permissions/assignable-targets']) == {'get'}
    assert set(paths['/permissions/group-grants']) == {'get', 'patch'}
    assert set(paths['/groups']) == {'get', 'post', 'put'}
    assert set(paths['/action-reviews']) == {'post'}

def test_admin_can_grant_and_revoke_connector_permission(api: FastApiAdminMcpPermissionApi) -> None:
    (status_code, _) = api.grant_connector('engineering', 'test')
    assert status_code == 204
    assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': ['test'], 'capabilities': []}
    (status_code, _) = api.revoke_connector('engineering', 'test')
    assert status_code == 204
    assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': [], 'capabilities': []}

def test_admin_can_grant_and_revoke_tool_permission(api: FastApiAdminMcpPermissionApi) -> None:
    (status_code, _) = api.grant_tool('engineering', 'test', 'get_default_response')
    assert status_code == 204
    assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': [], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'get_default_response'}]}
    (status_code, _) = api.revoke_tool('engineering', 'test', 'get_default_response')
    assert status_code == 204
    assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': [], 'capabilities': []}

def test_admin_can_update_group_permissions_with_mixed_diff(api: FastApiAdminMcpPermissionApi) -> None:
    api.grant_tool('engineering', 'test', 'get_default_response')
    (status_code, _) = api.update_group('engineering', {'connectors': [{'connector_id': 'test', 'permission_status': 'enabled'}], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}, {'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'get_default_response', 'permission_status': 'disabled'}]})
    assert status_code == 204
    assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': ['test'], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo'}]}

def test_partial_update_mixes_enable_and_disable_without_changing_omitted_permissions(api: FastApiAdminMcpPermissionApi) -> None:
    api.grant_connector('engineering', 'test')
    api.grant_tool('engineering', 'test', 'get_default_response')
    (status_code, _) = api.update_group('engineering', {'connectors': [{'connector_id': 'test', 'permission_status': 'disabled'}], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}]})
    assert status_code == 204
    assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': [], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo'}, {'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'get_default_response'}]}

@pytest.mark.parametrize('payload', [{'connectors': [], 'capabilities': []}, {'connectors': [{'connector_id': 'test', 'permission_status': 'enabled'}, {'connector_id': 'test', 'permission_status': 'disabled'}], 'capabilities': []}, {'connectors': [], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}, {'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'disabled'}]}])
def test_partial_update_rejects_empty_and_duplicate_payloads(registered_group_api: FastApiAdminMcpPermissionApi, payload: dict[str, object]) -> None:
    (status_code, body) = registered_group_api.update_group('engineering', payload)
    assert status_code == 422
    assert body['detail']['code'] == 'validation_error'

def test_partial_update_unknown_target_causes_no_partial_mutation(api: FastApiAdminMcpPermissionApi) -> None:
    api.grant_tool('engineering', 'test', 'get_default_response')
    (status_code, response) = api.update_group('engineering', {'connectors': [{'connector_id': 'test', 'permission_status': 'enabled'}], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'missing', 'permission_status': 'enabled'}]})
    assert status_code == 404
    assert response == {'detail': {'code': 'connector_capability_not_found'}}
    assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': [], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'get_default_response'}]}

def test_partial_update_does_not_register_a_missing_group(api: FastApiAdminMcpPermissionApi) -> None:
    path = '/api/admin/permissions/group-grants'
    current = api.client.get(path, params={'group_id': 'engineering'})
    response = api.client.patch(
        path, params={'group_id': 'new-team'},
        headers={'Group-Instance': current.headers['Group-Instance']},
        json={
            'operation': 'patch_connectors',
            'connectors': [{'connector_id': 'test', 'permission_status': 'enabled'}],
        },
    )
    assert response.status_code == 409
    assert response.json() == {'detail': {'code': 'group_instance_changed'}}
    assert api.get_group('new-team') == {'group_id': 'new-team', 'connector_ids': [], 'capabilities': []}
    groups = api.client.get('/api/admin/groups')
    assert groups.status_code == 200
    assert [group['group_id'] for group in groups.json()['groups']] == ['engineering']


def test_repeated_partial_update_is_idempotent_and_emits_only_effective_events(api: FastApiAdminMcpPermissionApi) -> None:
    payload = {'connectors': [], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}]}
    (first_status, _) = api.update_group('engineering', payload)
    (second_status, _) = api.update_group('engineering', payload)
    events = api.list_system_events('mcp.group_permission.changed')
    assert first_status == 204
    assert second_status == 204
    assert api.get_group('engineering')['capabilities'] == [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo'}]
    assert [event['event']['metadata'] for event in events] == [{'group_id': 'engineering', 'action': 'grant', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'echo', 'capability_kind': 'tool', 'capability_key': 'echo'}]

def test_unknown_permission_targets_are_rejected(api: FastApiAdminMcpPermissionApi) -> None:
    (connector_status, connector_response) = api.grant_connector('engineering', 'missing')
    (tool_status, tool_response) = api.grant_tool('engineering', 'test', 'missing')
    assert connector_status == 404
    assert connector_response == {'detail': {'code': 'connector_not_found'}}
    assert tool_status == 404
    assert tool_response == {'detail': {'code': 'connector_capability_not_found'}}
    assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': [], 'capabilities': []}

def test_downstream_grants_can_be_staged_but_only_published_enabled_tools_are_listed(registered_group_api: FastApiAdminMcpPermissionApi) -> None:
    api = registered_group_api
    _assert_test_connector_and_echo_tool_are_rejected(api)
    api.configure_test_connector()
    assert api.grant_connector('engineering', 'test')[0] == 204
    assert api.grant_tool('engineering', 'test', 'echo')[0] == 204
    targets = '/api/admin/permissions/assignable-targets'
    assert api.client.get(targets).raise_for_status().json() == {'connectors': [], 'capabilities': []}
    api.publish_test_connector()
    assert api.client.get(targets).raise_for_status().json() == {'connectors': [], 'capabilities': []}
    assert _enable_tools(api, 'test', 'echo')[0] == 200
    assert [item['capability_key'] for item in api.client.get(targets).raise_for_status().json()['capabilities']] == ['echo']

def _assert_test_connector_and_echo_tool_are_rejected(api: FastApiAdminMcpPermissionApi) -> None:
    (connector_status, connector_response) = api.grant_connector('engineering', 'test')
    (tool_status, tool_response) = api.grant_tool('engineering', 'test', 'echo')
    assert connector_status == 404
    assert connector_response == {'detail': {'code': 'connector_not_found'}}
    assert tool_status == 404
    assert tool_response == {'detail': {'code': 'connector_capability_not_found'}}

def test_diff_update_rejects_undiscovered_tool_then_succeeds_after_discovery(registered_group_api: FastApiAdminMcpPermissionApi) -> None:
    (disabled_status, disabled_response) = registered_group_api.update_group('engineering', {'connectors': [{'connector_id': 'test', 'permission_status': 'enabled'}], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}]})
    assert disabled_status == 404
    assert disabled_response == {'detail': {'code': 'connector_not_found'}}
    assert registered_group_api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': [], 'capabilities': []}
    registered_group_api.configure_test_connector()
    registered_group_api.publish_test_connector()
    (enable_status, _) = _enable_tools(registered_group_api, 'test', 'echo')
    (enabled_status, _) = registered_group_api.update_group('engineering', {'connectors': [{'connector_id': 'test', 'permission_status': 'enabled'}], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}]})
    assert enable_status == 200
    assert enabled_status == 204

def test_diff_update_shared_permissions_can_revoke_and_grant_tools(admin_permission_http: AdminPermissionHttp) -> None:
    client, _, factories, _ = admin_permission_http
    client.portal.call(seed_shared_tools, factories, 2)
    api = FastApiAdminMcpPermissionApi(client, factories.persistence_runtime)
    register_group(client, 'engineering')
    assert api.grant_tool('engineering', 'shared', 'read_0')[0] == 204
    saved_status, _ = api.update_group('engineering', {
        'connectors': [{'connector_id': 'shared', 'permission_status': 'enabled'}],
        'capabilities': [
            {'connector_id': 'shared', 'capability_kind': 'tool', 'capability_key': 'read_1', 'permission_status': 'enabled'},
            {'connector_id': 'shared', 'capability_kind': 'tool', 'capability_key': 'read_0', 'permission_status': 'disabled'},
        ],
    })
    assert saved_status == 204
    assert api.get_group('engineering') == {
        'group_id': 'engineering', 'connector_ids': ['shared'],
        'capabilities': [{'connector_id': 'shared', 'capability_kind': 'tool', 'capability_key': 'read_1'}],
    }


def test_admin_can_list_assignable_permission_targets(unseeded_api: FastApiAdminMcpPermissionApi) -> None:
    initial_response = unseeded_api.client.get('/api/admin/permissions/assignable-targets')
    assert initial_response.status_code == 200
    assert initial_response.json() == {'connectors': [], 'capabilities': []}
    unseeded_api.configure_test_connector()
    unseeded_api.publish_test_connector()
    _enable_tools(unseeded_api, 'test', 'echo')
    assigned_response = unseeded_api.client.get('/api/admin/permissions/assignable-targets')
    assert assigned_response.status_code == 200
    assert assigned_response.json() == {'connectors': [{'connector_id': 'test', 'display_name': 'Test Connector', 'icon_url': SHARED_ICON_URL}], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'display_name': 'Echo'}]}

def test_non_admin_cannot_manage_permissions() -> None:
    settings = APISettings(rest={'metrics_enabled': False}, admin_authentication={'mode': 'jwt', 'jwt_header_name': 'X-Forwarded-Access-Token', 'jwks_url': 'https://identity.example.com/.well-known/jwks.json', 'membership_claim': 'groups', 'required_membership': 'umbod-admins'}, connector_store={'type': 'inmemory'})
    with TestClient(create_app(settings=settings)) as client:
        response = client.get('/api/admin/permissions/assignable-targets')
        assert response.status_code == 401

def test_permissions_remain_visible_through_recreated_app() -> None:
    runtime = create_inmemory_runtime()
    with _create_api(runtime) as first_api:
        register_group(first_api.client, 'engineering')
        _provision_assignable_test_connector(first_api)
        assert first_api.grant_tool('engineering', 'test', 'echo')[0] == 204
        second_runtime = AppPersistenceRuntime(
            database=runtime.database, readiness=runtime.readiness,
        )
        second_app = _permission_app(second_runtime)
        assert second_app is not first_api.client.app

        async def read_recreated_group() -> None:
            async with second_app.router.lifespan_context(second_app), AsyncClient(
                transport=ASGITransport(app=second_app), base_url="http://testserver",
            ) as second_client:
                response = await second_client.get(
                    '/api/admin/permissions/group-grants', params={'group_id': 'engineering'},
                )
                assert response.status_code == 200
                assert response.json() == {
                    'group_id': 'engineering', 'resource_kind': 'all',
                    'grants': [{'resource': {
                        'kind': 'connector_capability', 'connector_id': 'test',
                        'capability_kind': 'tool', 'capability_key': 'echo',
                    }, 'action': 'use'}],
                }

        first_api.client.portal.call(read_recreated_group)

def test_admin_connector_grant_and_revoke_publish_permission_change_events(api: FastApiAdminMcpPermissionApi) -> None:
    (grant_status, _) = api.grant_connector('engineering', 'test')
    (revoke_status, _) = api.revoke_connector('engineering', 'test')
    events = api.list_system_events('mcp.group_permission.changed')
    assert grant_status == 204
    assert revoke_status == 204
    assert [stream_event['event']['event_type'] for stream_event in events] == ['mcp.group_permission.changed', 'mcp.group_permission.changed']
    assert [stream_event['event']['metadata'] for stream_event in events] == [{'group_id': 'engineering', 'action': 'grant', 'target_kind': 'connector', 'connector_id': 'test'}, {'group_id': 'engineering', 'action': 'revoke', 'target_kind': 'connector', 'connector_id': 'test'}]

def test_admin_tool_grant_and_revoke_publish_permission_change_events(api: FastApiAdminMcpPermissionApi) -> None:
    (grant_status, _) = api.grant_tool('engineering', 'test', 'echo')
    (revoke_status, _) = api.revoke_tool('engineering', 'test', 'echo')
    events = api.list_system_events('mcp.group_permission.changed')
    assert grant_status == 204
    assert revoke_status == 204
    assert [stream_event['event']['event_type'] for stream_event in events] == ['mcp.group_permission.changed', 'mcp.group_permission.changed']
    assert [stream_event['event']['metadata'] for stream_event in events] == [{'group_id': 'engineering', 'action': 'grant', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'echo', 'capability_kind': 'tool', 'capability_key': 'echo'}, {'group_id': 'engineering', 'action': 'revoke', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'echo', 'capability_kind': 'tool', 'capability_key': 'echo'}]

def test_admin_diff_update_publishes_permission_change_events(api: FastApiAdminMcpPermissionApi) -> None:
    api.grant_tool('engineering', 'test', 'get_default_response')
    (status_code, _) = api.update_group('engineering', {'connectors': [], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}, {'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'get_default_response', 'permission_status': 'disabled'}]})
    events = api.list_system_events('mcp.group_permission.changed')
    assert status_code == 204
    assert [stream_event['event']['metadata'] for stream_event in events] == DIFF_UPDATE_PERMISSION_CHANGE_METADATA

def _permission_app(runtime: PersistenceRuntime) -> FastAPI:
    settings = APISettings(
        rest={'metrics_enabled': False},
        admin_authentication={'mode': 'simulation', 'simulated_admin': True},
        connector_store={'type': 'inmemory'},
    )
    factories = ConnectorApiDependencyFactories.from_settings(
        settings, runtime,
    )
    return create_app_with_dependency_factories(factories)

@contextmanager
def _create_api(
    runtime: PersistenceRuntime,
) -> Iterator[FastApiAdminMcpPermissionApi]:
    with TestClient(_permission_app(runtime)) as client:
        yield FastApiAdminMcpPermissionApi(client, runtime)

def _provision_assignable_test_connector(api: FastApiAdminMcpPermissionApi) -> None:
    api.configure_test_connector()
    api.publish_test_connector()
    status, _ = _enable_tools(api, 'test', 'echo', 'get_default_response')
    assert status == 200

def _enable_tools(api: FastApiAdminMcpPermissionApi, connector_id: str, *operation_names: str) -> tuple[int, dict[str, object]]:
    response = api.client.patch(
        f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools',
        json={"operations": [activate("tool", name, "enabled") for name in operation_names]},
    )
    return (response.status_code, response.json())
