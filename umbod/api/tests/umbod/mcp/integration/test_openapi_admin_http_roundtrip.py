from umbod.config.connector_encryption import ConnectorCiphers
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.core.activation import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.connectors.openapi.stores import CATALOG_OPERATION_TABLE, CATALOG_SOURCE_TABLE, CONNECTOR_TABLE, CURRENT_CATALOG_HEADER_TABLE, OpenApiConnectorStoreService
from umbod.core.permissions.factories import create_group_permission_store
from umbod.infrastructure import AppPersistenceRuntime
from umbod.core.persistence import Database
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.mcp.runtime_options import StoreBackedConnectorRuntimeStateSourceStrategy
import json
import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
import httpx
import httpx2
import jwt
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from starlette.applications import Starlette
from umbod.config import AppConfig, McpConfig
from umbod.core.capabilities import (
    UnrestrictedCapabilityActivation,
    UnrestrictedCapabilityPublication,
    UnrestrictedCapabilityReadiness,
)
from umbod.core.connectors.openapi.catalog import StoreBackedOpenApiCapabilityCatalog
from umbod.core.network.http import HttpRedirectPolicy, HttpRequest, NoHttpBody
from umbod.core.permissions import CapabilityPermissionCatalog, ConnectorToolRef
from umbod.core.permissions.management import GroupPermissionManagementService
from tests.mcp_fixtures import empty_connector_plugins
from tests.support.connector_permissions import permission_grants
from umbod.mcp import public_app
from umbod.mcp.public_app import OpenApiRuntimeAdapters
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

class RecordingResponse:
    status_code = 200
    headers: Mapping[str, str] = {'content-type': 'application/json', 'x-outbound-secret': 'response-secret'}

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        yield json.dumps({'inventory': 'available', 'secret': 'response-secret'}).encode()

@asynccontextmanager
async def _response_context() -> AsyncIterator[RecordingResponse]:
    yield RecordingResponse()

class RecordingOutboundHttpClient:

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []

    def stream(self, request: HttpRequest) -> AbstractAsyncContextManager[RecordingResponse]:
        self.requests.append(request)
        return _response_context()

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

def _settings(token: str) -> AppConfig:
    return AppConfig(rest={'metrics_enabled': False}, connector_store={'type': 'inmemory'}, openapi_connectors={'json_import_max_bytes': 4096}, mcp=McpConfig(metrics_enabled=False, auth_mode='single_test_user', test_bearer_token=token, permission_group_claim='groups', connector_tool_exposure_mode='codemode', downstream_discovery_enabled=False, stateless_http=True), endpoints={'mcp_base_url': 'http://localhost'}, admin_authentication={'mode': 'simulation', 'simulated_admin': True}, connector_security={'configuration_secret': 'integration-configuration-secret', 'approval_state_key': 'integration-approval-state-key-with-sufficient-entropy'})

def _document() -> dict[str, Any]:
    return {'openapi': '3.1.0', 'info': {'title': 'Inventory', 'version': '1'}, 'servers': [{'url': 'https://inventory.example.test'}], 'paths': {'/items/{item_id}': {'get': {'operationId': 'getItem', 'summary': 'Get an inventory item', 'parameters': [{'name': 'item_id', 'in': 'path', 'required': True, 'schema': {'type': 'string'}}, {'name': 'expand', 'in': 'query', 'schema': {'type': 'string'}}, {'name': 'X-Trace', 'in': 'header', 'schema': {'type': 'string'}}], 'responses': {'200': {'description': 'OK'}}}}}}

def _http_transport(app: Starlette, token: str) -> StreamableHttpTransport:
    asgi_transport = httpx2.ASGITransport(app=app)

    def create_http_client(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=asgi_transport, **kwargs)
    return StreamableHttpTransport('http://localhost/mcp', headers={'Authorization': f'Bearer {token}'}, httpx_client_factory=create_http_client)

async def _grant_permission(database: Database, connector_id: str) -> None:
    permission_store = await create_group_permission_store(database)
    permissions = GroupPermissionManagementService(permission_store, CapabilityPermissionCatalog(StoreBackedOpenApiCapabilityCatalog(OpenApiConnectorStoreService(database, CONNECTOR_TABLE, CURRENT_CATALOG_HEADER_TABLE, CATALOG_SOURCE_TABLE, CATALOG_OPERATION_TABLE, CAPABILITY_ACTIVATION_STATE_TABLE)), 'openapi', UnrestrictedCapabilityPublication(), UnrestrictedCapabilityActivation(), UnrestrictedCapabilityReadiness(), validate_connector_availability=False, validate_tool_availability=False, include_connector_without_tools=False), NoopPermissionNotifier())
    result = await permissions.update_group_permissions(permission_grants(group_id='engineering', connector_ids=(), capabilities=(ConnectorToolRef(connector_id, 'getItem').as_capability(),)))
    assert result.status == 'applied'

@pytest.mark.asyncio
async def test_admin_openapi_connector_roundtrips_through_public_mcp_http(runtime_resources: AsyncExitStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    availability_path = tmp_path / 'connector-availability.json'
    availability_path.write_text('{"connectors": []}', encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(availability_path))
    bearer_secret = 'runtime-bearer-secret'
    token = jwt.encode({'sub': 'engineer@example.test', 'email': 'engineer@example.test', 'groups': ['engineering']}, key='', algorithm='none')
    settings = _settings(token)
    monkeypatch.setattr(public_app, "load_connector_plugins", empty_connector_plugins)
    configured_app = await public_app.load_configured_public_app_config(settings)
    base = configured_app.persistence_runtime
    runtime_resources.push_async_callback(base.shutdown)
    config = replace(
        configured_app,
        persistence_runtime=AppPersistenceRuntime(database=base.database, readiness=base.readiness),
        configured_source_strategy=StoreBackedConnectorRuntimeStateSourceStrategy(),
        api_base_url=None,
    )
    admin_runtime = AppPersistenceRuntime(database=base.database, readiness=base.readiness)
    admin_factories = ConnectorApiDependencyFactories.from_settings(
        APISettings.model_validate(settings.model_dump()), admin_runtime, [],
    )
    admin_app = create_app_with_dependency_factories(admin_factories)
    await runtime_resources.enter_async_context(admin_app.router.lifespan_context(admin_app))
    admin = await runtime_resources.enter_async_context(httpx.AsyncClient(
        transport=httpx.ASGITransport(app=admin_app), base_url="http://testserver",
    ))
    created = await admin.post('/api/admin/connectors/openapi', json={'display_name': 'Inventory', 'capability_description': 'Read inventory'})
    assert created.status_code == 201
    connector_id = created.json()['connector_id']
    imported = await admin.post(f'/api/admin/connectors/openapi/{connector_id}/imports', json={'document': _document(), 'approved_hosts': ['inventory.example.test']})
    configured = await admin.put(f'/api/admin/connectors/openapi/{connector_id}/configuration', json={'bearer_token': bearer_secret})
    published = await admin.put(f'/api/admin/connectors/openapi/{connector_id}/publication')
    activation_path = f'/api/admin/connectors/openapi/{connector_id}/tools/activation'
    enabled = await admin.put(activation_path, json={'tools': [{'tool_id': 'getItem', 'activation_status': 'enabled'}]})
    assert imported.status_code == 201
    assert configured.status_code == 200
    assert published.status_code == 200
    assert enabled.status_code == 200
    await _grant_permission(base.database, connector_id)
    outbound_factory = RecordingOutboundHttpClientFactory()
    ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
    context = await public_app.create_runtime_context(config, downstream_client_factory=await create_configured_downstream_client_factory(settings, config.persistence_runtime.database, ciphers=ciphers), openapi_adapters=OpenApiRuntimeAdapters(outbound_factory), ciphers=ciphers)
    context.group_permission_runtime_state.grant_tool('engineering', connector_id, 'getItem')
    app = await public_app.build_starlette_app(context)
    code = f'execute_openapi(connector_id="{connector_id}", operation_id="getItem", path={{"item_id": "item-7"}}, query={{"expand": "supplier"}}, headers={{"X-Trace": "trace-9"}}, body={{"state": "missing"}})'
    async with app.router.lifespan_context(app):
        async with Client(_http_transport(app, token)) as client:
            tools = await client.list_tools()
            search = await client.call_tool('search_tools', {'query': 'inventory'})
            executed = await client.call_tool('execute_code', {'code': code})
            applied_sequence = context.mcp.runtime_projection_health.last_applied_sequence
            disabled = await admin.put(activation_path, json={'tools': [{'tool_id': 'getItem', 'activation_status': 'disabled'}]})
            async with asyncio.timeout(5):
                while context.mcp.runtime_projection_health.last_applied_sequence <= applied_sequence:
                    await asyncio.sleep(0.01)
            unavailable_search = await client.call_tool('search_tools', {'query': 'inventory'})
            stale = await client.call_tool('execute_code', {'code': code})
    assert {tool.name for tool in tools} >= {'search_tools', 'execute_code'}
    serialized_tools = json.dumps([tool.input_schema for tool in tools]).lower()
    assert bearer_secret not in serialized_tools
    assert 'bearer_token' not in serialized_tools
    assert search.structured_content['matches'][0]['operation_name'] == 'getItem'
    assert executed.structured_content['outcome'] == 'success'
    assert executed.structured_content['final_value'] == {'status': 'success', 'code': None, 'message': 'OpenAPI capability executed.', 'http_status': 200, 'content_type': 'application/json', 'response_size_bytes': 55, 'truncated': False}
    assert bearer_secret not in json.dumps(executed.structured_content)
    assert 'response-secret' not in json.dumps(executed.structured_content)
    outbound_request, = outbound_factory.client.requests
    assert outbound_request.method == 'GET'
    assert outbound_request.url == 'https://inventory.example.test/items/item-7?expand=supplier'
    assert outbound_request.headers == {'x-trace': 'trace-9', 'Authorization': f'Bearer {bearer_secret}'}
    assert outbound_request.query == {}
    assert isinstance(outbound_request.body, NoHttpBody)
    assert outbound_request.timeout == settings.openapi_connectors.execution_read_timeout_seconds
    assert outbound_request.redirects is HttpRedirectPolicy.DENY
    assert disabled.status_code == 200
    assert unavailable_search.structured_content == {'matches': []}
    assert stale.structured_content['final_value']['code'] == 'capability_unavailable'
    assert len(outbound_factory.client.requests) == 1
