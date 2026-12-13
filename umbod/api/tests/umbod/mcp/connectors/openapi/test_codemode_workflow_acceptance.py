from umbod.config.connector_encryption import ConnectorCiphers
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from umbod.mcp.connectors.openapi.discovery_runtime import reconcile_openapi_discovery
from umbod.core.activation import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.connectors.openapi.stores import CATALOG_OPERATION_TABLE, CATALOG_SOURCE_TABLE, CONNECTOR_TABLE, CURRENT_CATALOG_HEADER_TABLE, OpenApiConnectorStoreService
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import PersistenceRuntime
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
import json
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
import jwt
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from starlette.routing import Mount
from fastmcp import Client, FastMCP
from fastmcp.server.auth.auth import AccessToken
from mcp.server.auth.middleware.auth_context import AuthenticatedUser, auth_context_var
from umbod.config import AppConfig, McpConfig
from umbod.core.capabilities import (
    UnrestrictedCapabilityActivation,
    UnrestrictedCapabilityPublication,
    UnrestrictedCapabilityReadiness,
)
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.connectors.native.runtime.tools import ConcreteConnectorToolMapping
from umbod.core.connectors.openapi.catalog import StoreBackedOpenApiCapabilityCatalog
from umbod.core.network.http import HttpRedirectPolicy, HttpRequest, NoHttpBody
from umbod.core.permissions import CapabilityPermissionCatalog, ConnectorPermissionUpdate, ConnectorToolRef, ToolPermissionUpdate, UpdateGroupPermissionsRequest
from umbod.core.permissions.management import GroupPermissionManagementService
from umbod.mcp.auth import MCPAuthProviderFactory
from umbod.mcp.auth.transport import configured_mcp_transport_authentication
from tests.mcp_fixtures import empty_connector_plugins
from tests.support.connector_permissions import permission_grants
from umbod.mcp.connectors.native import create_default_mcp_connector_runtime, default_runtime
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.mcp.public_app import OpenApiRuntimeAdapters, build_mcp, build_mcp_with_openapi_adapters
from umbod.rest.main import create_app
from umbod.rest.settings import APISettings

class FakeStreamResponse:
    status_code = 200
    headers: Mapping[str, str] = {'content-type': 'application/json', 'etag': 'safe-etag', 'x-secret': 'response-canary'}

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        yield json.dumps({'items': ['x' * 5000]}).encode()

@asynccontextmanager
async def _fake_stream_context() -> AsyncIterator[FakeStreamResponse]:
    yield FakeStreamResponse()

class RecordingOutboundHttpClient:

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []

    def stream(self, request: HttpRequest) -> AbstractAsyncContextManager[FakeStreamResponse]:
        self.requests.append(request)
        return _fake_stream_context()

    async def aclose(self) -> None:
        return None

class RecordingOutboundHttpClientFactory:

    def __init__(self) -> None:
        self.client = RecordingOutboundHttpClient()

    def create(self) -> RecordingOutboundHttpClient:
        return self.client

class NoopPermissionNotifier:

    def permissions_changed(self) -> bool:
        return False

def _document() -> dict[str, Any]:
    return {'openapi': '3.1.0', 'info': {'title': 'Inventory', 'version': '1'}, 'servers': [{'url': 'https://api.example.test'}], 'components': {'schemas': {'ItemUpdate': {'type': 'object', 'description': 'Fields used to update an inventory item.', 'properties': {'title': {'type': 'string', 'description': 'New inventory item title.', 'enum': ['Draft', 'Published']}, 'metadata': {'$ref': '#/components/schemas/ItemMetadata'}}, 'required': ['title'], 'additionalProperties': False}, 'ItemMetadata': {'type': 'object', 'properties': {'source': {'type': 'string', 'description': 'System that supplied the item.'}}, 'required': ['source'], 'additionalProperties': False}}}, 'paths': {'/items/{item_id}': {'get': {'operationId': 'getItem', 'summary': 'Get inventory item', 'parameters': [{'name': 'item_id', 'in': 'path', 'required': True, 'schema': {'type': 'string'}}, {'name': 'filter', 'in': 'query', 'schema': {'type': 'string'}}, {'name': 'X-Trace', 'in': 'header', 'schema': {'type': 'string'}}], 'requestBody': {'content': {'application/json': {'schema': {'$ref': '#/components/schemas/ItemUpdate'}}}}, 'responses': {'200': {'description': 'OK'}}}}}}

def _settings(exposure_mode: str, token: str) -> AppConfig:
    return AppConfig(connector_store={'type': 'inmemory'}, openapi_connectors={'json_import_max_bytes': 4096}, mcp=McpConfig(connector_tool_exposure_mode=exposure_mode, auth_mode='single_test_user', test_bearer_token=token, permission_group_claim='groups'), admin_authentication={'mode': 'simulation', 'simulated_admin': True})

def _unused_connector_operation() -> dict[str, object]:
    return {'unused': True}

async def _build(settings: AppConfig, factory: RecordingOutboundHttpClientFactory, persistence_runtime: PersistenceRuntime) -> FastMCP:
    default_runtime = await create_default_mcp_connector_runtime(settings, persistence_runtime)
    runtime = ConnectorRuntime(connector_registrations=({'id': 'acceptance', 'display_name': 'Acceptance', 'description': 'Acceptance boundary'},), connector_configuration_store=default_runtime.connector_configuration_store, connector_publishing_store=default_runtime.connector_publishing_store, connector_tool_mappings=(ConcreteConnectorToolMapping('acceptance', 'unused', 'Unused', _unused_connector_operation, {}),))
    ciphers = ConnectorCiphers.from_settings(settings.connector_security)
    return await build_mcp_with_openapi_adapters(settings, configured_mcp_transport_authentication(settings), runtime, (), OpenApiRuntimeAdapters(factory), persistence_runtime, telemetry=create_configured_mcp_telemetry(settings), downstream_client_factory=await create_configured_downstream_client_factory(settings, persistence_runtime.database, ciphers=ciphers), ciphers=ciphers)

async def _build_default(settings: AppConfig, persistence_runtime: PersistenceRuntime) -> FastMCP:
    default_runtime = await create_default_mcp_connector_runtime(settings, persistence_runtime)
    runtime = ConnectorRuntime(connector_registrations=({'id': 'acceptance', 'display_name': 'Acceptance', 'description': 'Acceptance boundary'},), connector_configuration_store=default_runtime.connector_configuration_store, connector_publishing_store=default_runtime.connector_publishing_store, connector_tool_mappings=(ConcreteConnectorToolMapping('acceptance', 'unused', 'Unused', _unused_connector_operation, {}),))
    return await build_mcp(settings, MCPAuthProviderFactory().create(settings), runtime, persistence_runtime)

async def _tool_names(mcp: FastMCP, token: str) -> set[str]:
    context_token = auth_context_var.set(AuthenticatedUser(_access_token(token)))
    try:
        async with Client(mcp) as client:
            return {tool.name for tool in await client.list_tools()}
    finally:
        auth_context_var.reset(context_token)

def _access_token(token: str) -> AccessToken:
    return AccessToken(token=token, client_id='engineer@example.test', scopes=[], claims=jwt.decode(token, options={'verify_signature': False}))

@pytest.fixture(autouse=True)
def connector_availability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / 'connector-availability.json'
    path.write_text('{"connectors": []}', encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(path))
    monkeypatch.setattr(default_runtime, 'load_connector_plugins', empty_connector_plugins)

@pytest.mark.asyncio
async def test_admin_to_codemode_execution_enforces_live_state() -> None:
    token = jwt.encode({'sub': 'engineer@example.test', 'email': 'engineer@example.test', 'groups': ['engineering']}, key='', algorithm='none')
    settings = _settings('codemode', token)
    app = create_app(settings=APISettings.model_validate(settings.model_dump()), connector_registrations=[])
    admin_app = next(route.app for route in app.routes if isinstance(route, Mount) and route.path == '/api/admin')
    captured: list[ConnectorApiDependencyFactories] = []

    def capture_factories(request: Request) -> ConnectorApiDependencyFactories:
        factories = get_connector_api_dependency_factories(request)
        captured.append(factories)
        return factories

    admin_app.dependency_overrides[get_connector_api_dependency_factories] = capture_factories
    admin = TestClient(app)
    connector_response = admin.post('/api/admin/connectors/openapi', json={'display_name': 'Inventory', 'capability_description': 'Manage inventory resources'})
    assert connector_response.status_code == 201
    connector_id = connector_response.json()['connector_id']
    imported = admin.post(f'/api/admin/connectors/openapi/{connector_id}/imports', json={'document': _document(), 'approved_hosts': ['api.example.test']})
    assert imported.status_code == 201
    assert admin.put(f'/api/admin/connectors/openapi/{connector_id}/publication').status_code == 200
    assert admin.put(f'/api/admin/connectors/openapi/{connector_id}/configuration', json={'bearer_token': 'runtime-token'}).status_code == 200
    activation_path = f'/api/admin/connectors/openapi/{connector_id}/tools/activation'
    enabled_activation = {'tools': [{'tool_id': 'getItem', 'activation_status': 'enabled'}]}
    disabled_activation = {'tools': [{'tool_id': 'getItem', 'activation_status': 'disabled'}]}
    assert admin.put(activation_path, json=enabled_activation).status_code == 200
    persistence_runtime = captured[0].persistence_runtime
    database = persistence_runtime.database
    permission_store = await create_group_permission_store(database)
    permissions = GroupPermissionManagementService(permission_store, CapabilityPermissionCatalog(StoreBackedOpenApiCapabilityCatalog(OpenApiConnectorStoreService(database, CONNECTOR_TABLE, CURRENT_CATALOG_HEADER_TABLE, CATALOG_SOURCE_TABLE, CATALOG_OPERATION_TABLE, CAPABILITY_ACTIVATION_STATE_TABLE)), 'openapi', UnrestrictedCapabilityPublication(), UnrestrictedCapabilityActivation(), UnrestrictedCapabilityReadiness(), validate_connector_availability=False, validate_tool_availability=False, include_connector_without_tools=False), NoopPermissionNotifier())
    operation = ConnectorToolRef(connector_id, 'getItem')
    assert (await permissions.update_group_permissions(permission_grants(group_id='engineering', connector_ids=(), capabilities=(operation.as_capability(),)))).status == 'applied'
    outbound_factory = RecordingOutboundHttpClientFactory()
    mcp = await _build(settings, outbound_factory, persistence_runtime)
    auth_context_var.set(AuthenticatedUser(_access_token(token)))
    async with Client(mcp, mode='2026-07-28') as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools}
        serialized_schemas = json.dumps([tool.input_schema for tool in tools]).lower()
        assert 'bearer_token' not in serialized_schemas
        assert 'authorization' not in serialized_schemas
        assert {'search_tools', 'execute_code'} <= names
        assert 'describe_openapi_capability' not in names
        assert 'execute_openapi_capability' not in names
        assert 'execute' not in names
        search_description = next((tool.description for tool in tools if tool.name == 'search_tools'))
        assert 'Inventory: Manage inventory resources (1 operations)' in search_description
        assert 'getItem' not in search_description
        assert 'item_id' not in search_description
        search = await client.call_tool('search_tools', {'query': 'inventory'})
        scoped_search = await client.call_tool('search_tools', {'query': 'inventory', 'connector_ids': ['unknown', connector_id]})
        denied_scoped_search = await client.call_tool('search_tools', {'query': 'inventory', 'connector_ids': ['unknown']})
        assert scoped_search.structured_content == search.structured_content
        assert denied_scoped_search.is_error is False
        assert denied_scoped_search.structured_content == {'matches': []}
        assert len(search.structured_content['matches']) == 1
        match = search.structured_content['matches'][0]
        assert match['tool_name'] == 'execute_openapi'
        assert match['connector_id'] == connector_id
        assert match['operation_name'] == 'getItem'
        input_schema = match['input_schema']
        assert input_schema['required'] == ['connector_id', 'operation_id', 'path', 'query', 'headers', 'body']
        assert input_schema['properties']['connector_id']['const'] == connector_id
        assert input_schema['properties']['operation_id']['const'] == 'getItem'
        assert set(input_schema['properties']['path']['properties']) == {'item_id'}
        assert input_schema['properties']['path']['required'] == ['item_id']
        assert set(input_schema['properties']['query']['properties']) == {'filter'}
        assert set(input_schema['properties']['headers']['properties']) == {'X-Trace'}
        body_schema = input_schema['properties']['body']
        assert 'oneOf' in body_schema
        body_value_schema = body_schema['oneOf'][1]['properties']['value']
        assert '$ref' not in json.dumps(body_value_schema)
        assert body_value_schema['description'] == 'Fields used to update an inventory item.'
        assert body_value_schema['required'] == ['title']
        assert body_value_schema['additionalProperties'] is False
        assert body_value_schema['properties']['title']['description'] == 'New inventory item title.'
        assert body_value_schema['properties']['title']['enum'] == ['Draft', 'Published']
        metadata_schema = body_value_schema['properties']['metadata']
        assert metadata_schema['required'] == ['source']
        assert metadata_schema['properties']['source']['description'] == 'System that supplied the item.'
        code = f'execute_openapi(connector_id="{connector_id}", operation_id="getItem", path={{"item_id": "safe-item"}}, query={{"filter": "raw-request-canary"}}, headers={{"X-Trace": "secret-canary"}}, body={{"state": "missing"}})'
        executed = await client.call_tool('execute_code', {'code': code})
        assert executed.structured_content['outcome'] == 'success'
        result = executed.structured_content['final_value']
        assert result == {'status': 'success', 'code': None, 'message': 'OpenAPI capability executed.', 'http_status': 200, 'content_type': 'application/json', 'response_size_bytes': 4096, 'truncated': True}
        outbound_request, = outbound_factory.client.requests
        assert outbound_request.method == 'GET'
        assert outbound_request.url == 'https://api.example.test/items/safe-item?filter=raw-request-canary'
        assert outbound_request.headers == {'x-trace': 'secret-canary', 'Authorization': 'Bearer runtime-token'}
        assert outbound_request.query == {}
        assert isinstance(outbound_request.body, NoHttpBody)
        assert outbound_request.timeout == settings.openapi_connectors.execution_read_timeout_seconds
        assert outbound_request.redirects is HttpRedirectPolicy.DENY
        ask_policy = {'tools': [{'tool_id': 'getItem', 'invocation_mode': 'ask', 'expected_policy_revision': 0}]}
        assert admin.put(activation_path, json=ask_policy).status_code == 200
        ask_execution = await client.call_tool('execute_code', {'code': code})
        assert ask_execution.structured_content['final_value']['code'] == 'outbound_failed'
        assert len(outbound_factory.client.requests) == 1
        direct_policy = {'tools': [{'tool_id': 'getItem', 'invocation_mode': 'direct', 'expected_policy_revision': 1}]}
        assert admin.put(activation_path, json=direct_policy).status_code == 200
        assert admin.put(activation_path, json=disabled_activation).status_code == 200
        await reconcile_openapi_discovery(mcp)
        targets = admin.get('/api/admin/permissions/assignable-targets').json()
        assert (connector_id, 'getItem') not in {(item['connector_id'], item['capability_key']) for item in targets['capabilities']}
        unavailable_tools = await client.list_tools()
        unavailable_description = next((tool.description for tool in unavailable_tools if tool.name == 'search_tools'))
        assert 'Inventory (1)' not in unavailable_description
        unavailable_search = await client.call_tool('search_tools', {'query': 'inventory'})
        assert unavailable_search.structured_content['matches'] == []
        unavailable_execution = await client.call_tool('execute_code', {'code': code})
        assert unavailable_execution.structured_content['final_value']['code'] == 'capability_unavailable'
        assert len(outbound_factory.client.requests) == 1
        assert (await permission_store.list_group_permissions('engineering')).tools == (operation,)
        assert admin.put(activation_path, json=enabled_activation).status_code == 200
        await reconcile_openapi_discovery(mcp)
        await permissions.update_group_permissions(UpdateGroupPermissionsRequest(group_id='engineering', connectors=(), capabilities=(ToolPermissionUpdate(operation, 'disabled').as_capability_update(),)))
        denied = await client.call_tool('execute_code', {'code': code})
        assert denied.structured_content['final_value']['code'] == 'capability_unavailable'
        assert len(outbound_factory.client.requests) == 1
        assert (await permissions.update_group_permissions(UpdateGroupPermissionsRequest(group_id='engineering', connectors=(ConnectorPermissionUpdate(connector_id, 'enabled'),), capabilities=()))).status == 'applied'
        connector_authorized = await client.call_tool('search_tools', {'query': 'inventory'})
        assert len(connector_authorized.structured_content['matches']) == 1
        assert admin.put(activation_path, json=disabled_activation).status_code == 200
        await reconcile_openapi_discovery(mcp)
        connector_disabled = await client.call_tool('search_tools', {'query': 'inventory'})
        assert connector_disabled.structured_content['matches'] == []
        disabled_execution = await client.call_tool('execute_code', {'code': code})
        assert disabled_execution.structured_content['final_value']['code'] == 'capability_unavailable'
        assert len(outbound_factory.client.requests) == 1
        assert admin.put(activation_path, json=enabled_activation).status_code == 200
        await reconcile_openapi_discovery(mcp)
        assert (await permissions.update_group_permissions(UpdateGroupPermissionsRequest(group_id='engineering', connectors=(ConnectorPermissionUpdate(connector_id, 'disabled'),), capabilities=()))).status == 'applied'
        revoked_tools = await client.list_tools()
        revoked_description = next((tool.description for tool in revoked_tools if tool.name == 'search_tools'))
        assert 'Inventory (1)' not in revoked_description
        revoked_search = await client.call_tool('search_tools', {'query': 'inventory'})
        assert revoked_search.structured_content['matches'] == []
        revoked_execution = await client.call_tool('execute_code', {'code': code})
        assert revoked_execution.structured_content['final_value']['code'] == 'capability_unavailable'
        assert len(outbound_factory.client.requests) == 1
    for mode in ('direct', 'deferred'):
        mode_names = await _tool_names(await _build_default(_settings(mode, token), persistence_runtime), token)
        assert not {'search_openapi_capabilities', 'describe_openapi_capability', 'execute_openapi_capability'}.intersection(mode_names)
