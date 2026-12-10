from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict

import json
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.connector_grant_http import register_group, request_connector_grant_patch
from tests.support.connector_permissions import connector_permissions_from_assignments
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import AppPersistenceRuntime
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.settings import APISettings
from tests.support.connector_plugins import TestConnectorPlugin
NATIVE_ICON_URL = 'data:image/svg+xml;base64,PHN2Zy8+'


DIFF_UPDATE_PERMISSION_CHANGE_METADATA: list[dict[str, str]] = [{'group_id': 'engineering', 'action': 'grant', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'get_default_response', 'capability_kind': 'tool', 'capability_key': 'get_default_response'}, {'group_id': 'engineering', 'action': 'grant', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'echo', 'capability_kind': 'tool', 'capability_key': 'echo'}, {'group_id': 'engineering', 'action': 'revoke', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'get_default_response', 'capability_kind': 'tool', 'capability_key': 'get_default_response'}]

class FastApiAdminMcpPermissionApi:

    def __init__(self, client: TestClient) -> None:
        self.client = client

    def list_groups(self) -> dict[str, object]:
        return self.client.get('/api/admin/permissions/groups').json()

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

    def configure_test_connector(self) -> tuple[int, dict[str, object]]:
        response = self.client.put('/api/admin/connectors/catalog/test/configuration', json={'configuration': {'instance_name': 'Demo', 'api_key': 'test-key', 'default_response': 'Hello from test connector'}})
        return (response.status_code, response.json())

    def publish_test_connector(self) -> tuple[int, dict[str, object]]:
        response = self.client.put('/api/admin/connectors/catalog/test/publication')
        return (response.status_code, response.json())

@pytest.fixture
def unseeded_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastApiAdminMcpPermissionApi]:
    with _create_api(tmp_path, monkeypatch, create_inmemory_runtime()) as permission_api:
        yield permission_api

@pytest.fixture
def registered_group_api(unseeded_api: FastApiAdminMcpPermissionApi) -> FastApiAdminMcpPermissionApi:
    register_group(unseeded_api.client, 'engineering')
    return unseeded_api

@pytest.fixture
def api(registered_group_api: FastApiAdminMcpPermissionApi) -> FastApiAdminMcpPermissionApi:
    _provision_assignable_test_connector(registered_group_api)
    return registered_group_api

def test_openapi_exposes_only_aggregate_group_permission_mutations(unseeded_api: FastApiAdminMcpPermissionApi) -> None:
    response = unseeded_api.client.get('/api/admin/openapi.json')
    assert response.status_code == 200
    paths = response.json()['paths']
    assert set(paths['/permissions/assignable-targets']) == {'get'}
    assert '/permissions/group-permissions' not in paths
    assert set(paths['/permissions/group-grants']) == {'get', 'patch'}
    assert set(paths['/permissions/groups']) == {'get'}
    assert not any(path.startswith('/mcp-permissions/') for path in paths)
    assert set(paths['/permissions/groups/{group_id}']) == {'post', 'delete'}
    assert '/permissions/groups/{group_id}/permissions' not in paths
    assert '/permissions/groups/{group_id}/connectors/{connector_id}' not in paths
    assert '/permissions/groups/{group_id}/tools' not in paths
    assert '/permissions/groups/{group_id}/tools/{connector_id}/{operation_name}' not in paths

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
    assert api.list_groups() == {'groups': [{'group_id': 'engineering'}]}


def test_repeated_partial_update_is_idempotent_and_emits_only_effective_events(api: FastApiAdminMcpPermissionApi) -> None:
    payload = {'connectors': [], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}]}
    (first_status, _) = api.update_group('engineering', payload)
    (second_status, _) = api.update_group('engineering', payload)
    events = api.list_system_events('mcp.group_permission.changed')
    assert first_status == 204
    assert second_status == 204
    assert api.get_group('engineering')['capabilities'] == [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo'}]
    assert [event['event']['metadata'] for event in events] == [{'group_id': 'engineering', 'action': 'grant', 'target_kind': 'tool', 'connector_id': 'test', 'operation_name': 'echo', 'capability_kind': 'tool', 'capability_key': 'echo'}]

def test_admin_can_list_all_group_permissions(api: FastApiAdminMcpPermissionApi) -> None:
    api.grant_connector('engineering', 'test')
    register_group(api.client, 'support')
    api.grant_tool('support', 'test', 'echo')
    assert api.list_groups() == {'groups': [{'group_id': 'engineering'}, {'group_id': 'support'}]}

def test_unknown_permission_targets_are_rejected(api: FastApiAdminMcpPermissionApi) -> None:
    (connector_status, connector_response) = api.grant_connector('engineering', 'missing')
    (tool_status, tool_response) = api.grant_tool('engineering', 'test', 'missing')
    assert connector_status == 404
    assert connector_response == {'detail': {'code': 'connector_not_found'}}
    assert tool_status == 404
    assert tool_response == {'detail': {'code': 'connector_capability_not_found'}}
    assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': [], 'capabilities': []}

def test_permission_targets_require_configured_published_connector_and_enabled_tool(registered_group_api: FastApiAdminMcpPermissionApi) -> None:
    _assert_test_connector_and_echo_tool_are_rejected(registered_group_api)
    (configure_status, _) = registered_group_api.configure_test_connector()
    assert configure_status == 200
    _assert_test_connector_and_echo_tool_are_rejected(registered_group_api)
    (publish_status, _) = registered_group_api.publish_test_connector()
    (published_connector_status, _) = registered_group_api.grant_connector('engineering', 'test')
    (published_tool_status, published_tool_response) = registered_group_api.grant_tool('engineering', 'test', 'echo')
    assert publish_status == 200
    assert published_connector_status == 204
    assert published_tool_status == 404
    assert published_tool_response == {'detail': {'code': 'connector_capability_not_found'}}
    (enable_status, _) = _enable_tool(registered_group_api, 'test', 'echo')
    (enabled_tool_status, _) = registered_group_api.grant_tool('engineering', 'test', 'echo')
    assert enable_status == 200
    assert enabled_tool_status == 204

def _assert_test_connector_and_echo_tool_are_rejected(api: FastApiAdminMcpPermissionApi) -> None:
    (connector_status, connector_response) = api.grant_connector('engineering', 'test')
    (tool_status, tool_response) = api.grant_tool('engineering', 'test', 'echo')
    assert connector_status == 404
    assert connector_response == {'detail': {'code': 'connector_not_found'}}
    assert tool_status == 404
    assert tool_response == {'detail': {'code': 'connector_capability_not_found'}}

def test_diff_update_rejects_disabled_tool_then_succeeds_after_enabling_tool(registered_group_api: FastApiAdminMcpPermissionApi) -> None:
    registered_group_api.configure_test_connector()
    registered_group_api.publish_test_connector()
    (disabled_status, disabled_response) = registered_group_api.update_group('engineering', {'connectors': [{'connector_id': 'test', 'permission_status': 'enabled'}], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}]})
    assert disabled_status == 404
    assert disabled_response == {'detail': {'code': 'connector_capability_not_found'}}
    (enable_status, _) = _enable_tool(registered_group_api, 'test', 'echo')
    (enabled_status, _) = registered_group_api.update_group('engineering', {'connectors': [{'connector_id': 'test', 'permission_status': 'enabled'}], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'permission_status': 'enabled'}]})
    assert enable_status == 200
    assert enabled_status == 204

def test_diff_update_openapi_permissions_can_revoke_and_grant_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    availability_path = tmp_path / 'connector-availability.json'
    availability_path.write_text('{"connectors": []}', encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(availability_path))
    settings = APISettings(rest={'metrics_enabled': False}, admin_authentication={'mode': 'simulation', 'simulated_admin': True}, connector_store={'type': 'inmemory'})
    with TestClient(create_app(settings=settings, connector_registrations=[])) as client:
        api = FastApiAdminMcpPermissionApi(client)
        register_group(client, 'engineering')
        created = api.client.post('/api/admin/connectors/openapi', json={'display_name': 'Inventory', 'capability_description': 'Manage inventory resources'})
        connector_id = str(created.json()['connector_id'])
        document = {'openapi': '3.1.0', 'info': {'title': 'Inventory', 'version': '1'}, 'servers': [{'url': 'https://api.example.com'}], 'paths': {'/items': {'get': {'operationId': 'listItems', 'responses': {'200': {'description': 'ok'}}}, 'post': {'operationId': 'createItem', 'responses': {'200': {'description': 'ok'}}}}}}
        assert api.client.post(f'/api/admin/connectors/openapi/{connector_id}/imports', json={'document': document, 'approved_hosts': ['api.example.com']}).status_code == 201
        assert api.client.put(f'/api/admin/connectors/openapi/{connector_id}/publication').status_code == 200
        assert api.client.put(f'/api/admin/connectors/openapi/{connector_id}/tools/activation', json={'tools': [{'tool_id': operation_id, 'activation_status': 'enabled'} for operation_id in ('listItems', 'createItem')]}).status_code == 200
        assert api.grant_tool('engineering', connector_id, 'listItems')[0] == 204
        (saved_status, _) = api.update_group('engineering', {'connectors': [{'connector_id': connector_id, 'permission_status': 'enabled'}], 'capabilities': [{'connector_id': connector_id, 'capability_kind': 'tool', 'capability_key': 'createItem', 'permission_status': 'enabled'}, {'connector_id': connector_id, 'capability_kind': 'tool', 'capability_key': 'listItems', 'permission_status': 'disabled'}]})
        assert saved_status == 204
        assert api.get_group('engineering') == {'group_id': 'engineering', 'connector_ids': [connector_id], 'capabilities': [{'connector_id': connector_id, 'capability_kind': 'tool', 'capability_key': 'createItem'}]}

def test_admin_can_list_assignable_permission_targets(unseeded_api: FastApiAdminMcpPermissionApi) -> None:
    initial_response = unseeded_api.client.get('/api/admin/permissions/assignable-targets')
    assert initial_response.status_code == 200
    assert initial_response.json() == {'connectors': [], 'capabilities': []}
    unseeded_api.configure_test_connector()
    unseeded_api.publish_test_connector()
    _enable_tool(unseeded_api, 'test', 'echo')
    assigned_response = unseeded_api.client.get('/api/admin/permissions/assignable-targets')
    assert assigned_response.status_code == 200
    assert assigned_response.json() == {'connectors': [{'connector_id': 'test', 'display_name': 'Test Connector', 'icon_url': NATIVE_ICON_URL}], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo', 'display_name': 'Echo'}]}

def test_non_admin_cannot_manage_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    availability_path = tmp_path / 'connector-availability.json'
    availability_path.write_text(json.dumps({'connectors': [{'id': 'test'}]}), encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(availability_path))
    settings = APISettings(rest={'metrics_enabled': False}, admin_authentication={'mode': 'jwt', 'jwt_header_name': 'X-Forwarded-Access-Token', 'jwks_url': 'https://identity.example.com/.well-known/jwks.json', 'membership_claim': 'groups', 'required_membership': 'umbod-admins'}, connector_store={'type': 'inmemory'})
    with TestClient(create_app(settings=settings, connector_registrations=[TestConnectorPlugin.registration()])) as client:
        response = client.get('/api/admin/permissions/groups')
        assert response.status_code == 401

def test_permissions_remain_visible_through_recreated_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = create_inmemory_runtime()
    with _create_api(tmp_path, monkeypatch, runtime) as first_api:
        register_group(first_api.client, 'engineering')
        _provision_assignable_test_connector(first_api)
        assert first_api.grant_tool('engineering', 'test', 'echo')[0] == 204
        second_runtime = AppPersistenceRuntime(
            database=runtime.database, readiness=runtime.readiness,
        )
        second_app = _permission_app(tmp_path, monkeypatch, second_runtime)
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

def test_runtime_can_read_current_group_permissions(api: FastApiAdminMcpPermissionApi) -> None:
    api.grant_tool('engineering', 'test', 'echo')
    response = api.client.get('/system/mcp-permissions/groups')
    assert response.status_code == 200
    assert response.json() == {'groups': [{'group_id': 'engineering', 'connector_ids': [], 'capabilities': [{'connector_id': 'test', 'capability_kind': 'tool', 'capability_key': 'echo'}]}]}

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

def _permission_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: PersistenceRuntime) -> FastAPI:
    availability_path = tmp_path / 'connector-availability.json'
    availability_path.write_text(json.dumps({'connectors': [{'id': 'test'}]}), encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(availability_path))
    settings = APISettings(
        rest={'metrics_enabled': False},
        admin_authentication={'mode': 'simulation', 'simulated_admin': True},
        connector_store={'type': 'inmemory'},
    )
    factories = ConnectorApiDependencyFactories.from_settings(
        settings, runtime, [{**TestConnectorPlugin.registration(), 'icon_data_url': NATIVE_ICON_URL}],
    )
    return create_app_with_dependency_factories(factories)

@contextmanager
def _create_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: PersistenceRuntime,
) -> Iterator[FastApiAdminMcpPermissionApi]:
    with TestClient(_permission_app(tmp_path, monkeypatch, runtime)) as client:
        yield FastApiAdminMcpPermissionApi(client)

def _provision_assignable_test_connector(api: FastApiAdminMcpPermissionApi) -> None:
    api.configure_test_connector()
    api.publish_test_connector()
    _enable_tool(api, 'test', 'echo')
    _enable_tool(api, 'test', 'get_default_response')

def _enable_tool(api: FastApiAdminMcpPermissionApi, connector_id: str, operation_name: str) -> tuple[int, dict[str, object]]:
    response = api.client.put(f'/api/admin/connectors/catalog/{connector_id}/tools/activation', json={'tools': [{'tool_id': operation_name, 'activation_status': 'enabled'}]})
    return (response.status_code, response.json())
