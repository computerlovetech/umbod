from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID
import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from umbod.core.connectors.downstream_mcp.connection import DownstreamMcpConnectionConfiguration
from fastapi.testclient import TestClient
from tests.umbod.rest.connectors.deletion_review_http import DeletionReviewHttp
from tests.support.admin_applications import admin_application
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from tests.support.capability_operations import activate, invocation_policy
from umbod.rest.connectors import downstream_mcp_router
from umbod.rest.connectors.configuration import router as configuration_router
from umbod.rest.connectors.capabilities import router as capabilities_router
from umbod.rest.connectors.inventory import router as inventory_router
from tests.support.activation import InMemoryActivationStore
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.rest.connectors.dependencies import get_capability_activation_store
from umbod.core.capabilities.descriptions import (
    ConnectorCapabilityDescriptionKey,
    ConnectorCapabilityDescriptionOverrideStore,
    OverriddenCapabilityDescription,
    SetCapabilityDescriptionOverride,
)
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt, DiscoveredResource, DiscoveredResourceTemplate, DiscoveredServerIcon,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoveredCapabilities, DiscoveredCapabilityTool, DownstreamConnectorValidationFailed, DownstreamConnectorValidationResult, DownstreamConnectorValidationSucceeded, ProbeCapabilities, ProbeFailed, ScriptedDownstreamMcpProbe
from contextlib import nullcontext
from umbod.rest.connectors.configuration_dependencies import ProbeFactory, get_configuration_probe_factory
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_connector_probe
from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.permissions.domain import ConnectorPermissionUpdate, UpdateGroupPermissionsRequest
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.connectors.dependencies import get_connector_capability_description_override_store
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.settings import APISettings

@pytest.fixture(autouse=True)
def connector_availability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / 'connector-availability.json'
    path.write_text('{"connectors": []}', encoding='utf-8')
    monkeypatch.setenv('UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH', str(path))

def _probe(results: Sequence[DownstreamConnectorValidationResult], canonical_endpoint_url: str, capabilities: DiscoveredCapabilities) -> ScriptedDownstreamMcpProbe:
    return ScriptedDownstreamMcpProbe(tuple((ProbeFailed(code=result.code) if isinstance(result, DownstreamConnectorValidationFailed) else ProbeCapabilities(capabilities=capabilities, endpoint_url=canonical_endpoint_url) for result in results)))

def _client(admin: bool=True, validation_results: Sequence[DownstreamConnectorValidationResult]=(DownstreamConnectorValidationSucceeded(),) * 20, canonical_endpoint_url: str='https://example.test/mcp', capabilities: DiscoveredCapabilities=DiscoveredCapabilities(tools=())) -> TestClient:
    settings = APISettings(runtime={"profile": "local", "auth": "dev"}, connector_store={'type': 'inmemory'}, admin_authentication={'mode': 'simulation', 'simulated_admin': admin}, rest={'metrics_enabled': False})
    app = create_app(settings=settings, connector_registrations=[])
    _install_probe(app, _probe(validation_results, canonical_endpoint_url, capabilities))
    return TestClient(app, base_url=settings.endpoints.site_base_url)


def _install_probe(app: FastAPI, probe: ScriptedDownstreamMcpProbe) -> None:
    def probe_override() -> ScriptedDownstreamMcpProbe:
        return probe

    def probe_factory() -> ProbeFactory:
        return lambda _stores: nullcontext(probe)

    admin_app = cast(FastAPI, next(route.app for route in app.routes if route.path == "/api/admin"))
    admin_app.dependency_overrides[get_downstream_connector_probe] = probe_override
    admin_app.dependency_overrides[get_configuration_probe_factory] = probe_factory


@pytest.fixture(scope="module")
def connector_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(
        downstream_mcp_router, configuration_router, capabilities_router, inventory_router, reuse_routes=reuse_admin_routes,
    )


@pytest.fixture
def validation_app(connector_routes: FastApiTestApplicationFactory) -> FastAPI:
    settings = APISettings(
        connector_store={"type": "inmemory"}, admin_authentication={"mode": "simulation", "simulated_admin": True},
        rest={"metrics_enabled": False},
    )
    return admin_application(connector_routes.create(), settings)


@pytest.fixture
def validation_client(validation_app: FastAPI) -> Iterator[TestClient]:
    _install_probe(validation_app, _probe(
        (DownstreamConnectorValidationSucceeded(),), "https://example.test/mcp", DiscoveredCapabilities(tools=()),
    ))
    with TestClient(validation_app) as client:
        yield client


@pytest.fixture
def capability_client(validation_app: FastAPI) -> Iterator[TestClient]:
    _install_probe(validation_app, _probe((DownstreamConnectorValidationSucceeded(),), "https://example.test/mcp", _echo_catalog()))
    with TestClient(validation_app) as client:
        yield client


def _payload(token: str='secret') -> dict[str, Any]:
    return {'metadata': {'display_name': 'Alpha', 'capability_description': 'Manage downstream tools', 'public_path': '/mcp/proxies/alpha'}, 'configuration': {'endpoint_url': 'https://example.test/mcp', 'auth_mode': 'static_bearer', 'bearer_token': token}}

@pytest.mark.parametrize(("kind", "method", "suffix"), [
    ("mcp", "GET", ""),
    ("mcp", "PUT", ""),
    ("mcp", "POST", "/validations"),
    ("downstream_mcp", "GET", ""),
    ("downstream_mcp", "POST", "/validations"),
])
def test_rejected_configuration_operations_leave_downstream_connector_unchanged(
    kind: str, method: str, suffix: str,
) -> None:
    client = _client()
    created = client.post("/api/admin/connectors/mcp", json=_payload()).raise_for_status().json()
    connector_id = created["connector_id"]
    configuration = {
        "auth_mode": "static_bearer", "endpoint_url": "https://changed.example.test/mcp",
        "bearer_token": "private-replacement",
    }
    response = client.request(
        method, f"/api/admin/connectors/{kind}/{connector_id}/configuration{suffix}",
        json={"configuration": configuration} if method != "GET" else None,
    )

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "invalid_configuration_request"}}
    assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json() == created


@pytest.mark.parametrize("changes", [
    {"endpoint_url": "https://changed.example.test/mcp"},
    {"endpoint_url": "https://example.test/other"},
    {"header_type": "basic"},
    {"header_type": "custom", "custom_header_name": "X-Token"},
])
def test_saved_token_cannot_be_probed_against_a_changed_destination(validation_client: TestClient, changes: dict[str, str]) -> None:
    client = validation_client
    created = client.post("/api/admin/connectors/mcp", json=_payload()).raise_for_status().json()
    connector_id = created["connector_id"]
    response = client.put(
        f"/api/admin/connectors/downstream_mcp/{connector_id}/configuration",
        json={
            "configuration": {"auth_mode": "static_bearer", "endpoint_url": created["endpoint_url"], **changes},
            "metadata": {"display_name": "Rejected"},
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "credential_missing"
    assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json() == created


def test_combined_save_probes_once_and_replaces_the_published_connection() -> None:
    client = _client(capabilities=_echo_catalog())
    created = client.post("/api/admin/connectors/mcp", json=_payload()).raise_for_status().json()
    connector_id = created["connector_id"]
    path = f"/api/admin/connectors/downstream_mcp/{connector_id}"
    client.post(f"{path}/publish").raise_for_status()
    endpoint = "https://new.test/mcp"
    probe = _probe((DownstreamConnectorValidationSucceeded(),), endpoint, _echo_catalog())
    _install_probe(cast(FastAPI, client.app), probe)
    metadata = {"display_name": "Accounting", "tool_name_prefix": "Accounts", "public_path": "/mcp/proxies/accounts"}
    response = client.put(f"{path}/configuration", json={
        "configuration": {"auth_mode": "none", "endpoint_url": endpoint}, "metadata": metadata,
    }).raise_for_status()

    assert len(probe.commands) == 1
    assert response.json()["display_name"] == "Accounting"
    assert response.json()["configured_secrets"] == []
    stored = client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").raise_for_status().json()
    assert metadata.items() <= stored.items()
    assert stored["capability_description"] == created["capability_description"]
    assert stored["endpoint_url"] == endpoint
    assert stored["auth_mode"] == "none"
    assert stored["publication_status"] == "unpublished"


@pytest.mark.parametrize("extra", [
    {"metadata": None}, {"metadata": {}}, {"metadata": {"display_name": None}},
    {"metadata": {"display_name": 5}}, {"metadata": {"public_path": "/invalid"}},
    {"metadata": {"bearer_token": "private-replacement"}}, {"metadata": {"tool_name_prefix": "a.b"}},
    {"expected_revision": "a" * 64},
])
def test_invalid_combined_envelope_is_rejected_before_probe(validation_app: FastAPI, extra: dict[str, object]) -> None:
    probe = ScriptedDownstreamMcpProbe(())
    _install_probe(validation_app, probe)
    with TestClient(validation_app) as client:
        response = client.put("/api/admin/connectors/downstream_mcp/alpha/configuration", json={
            "configuration": _payload()["configuration"], **extra,
        })
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_configuration_request"}}
    assert not probe.commands


def test_metadata_patch_during_combined_discovery_wins_without_replacing_the_connection() -> None:
    client = _client()
    created = client.post("/api/admin/connectors/mcp", json=_payload()).raise_for_status().json()
    connector_id = created["connector_id"]

    class ConcurrentPatch(ScriptedDownstreamMcpProbe):
        async def probe(self, configuration: DownstreamMcpConnectionConfiguration) -> ProbeCapabilities:
            async with AsyncClient(transport=ASGITransport(app=client.app), base_url="http://testserver") as other:
                patch = await other.patch(f"/api/admin/connectors/mcp/{connector_id}", json={"display_name": "Concurrent"})
                patch.raise_for_status()
            return ProbeCapabilities(capabilities=_echo_catalog(), endpoint_url=created["endpoint_url"])

    _install_probe(cast(FastAPI, client.app), ConcurrentPatch(()))
    response = client.put(f"/api/admin/connectors/downstream_mcp/{connector_id}/configuration", json={
        "configuration": {"auth_mode": "none", "endpoint_url": created["endpoint_url"]},
        "metadata": {"display_name": "Rejected", "tool_name_prefix": "Rejected"},
    })
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "connector_conflict"
    stored = client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").raise_for_status().json()
    assert stored == {**created, "display_name": "Concurrent"}


def test_combined_save_requires_admin_access() -> None:
    response = _client(admin=False).put("/api/admin/connectors/downstream_mcp/alpha/configuration", json=_payload())
    assert response.status_code == 403


@pytest.mark.parametrize(("field", "conflict_code"), [
    ("public_path", "public_path_conflict"), ("tool_name_prefix", "public_tool_name_conflict"),
])
def test_combined_conflict_preserves_both_sections(field: str, conflict_code: str) -> None:
    client = _client(capabilities=_echo_catalog())
    first = client.post("/api/admin/connectors/mcp", json=_payload()).raise_for_status().json()
    second = _payload()
    second["metadata"].update(display_name="Bravo", public_path="/mcp/proxies/bravo")
    other = client.post("/api/admin/connectors/mcp", json=second).raise_for_status().json()
    for connector in (first, other):
        client.post(f"/api/admin/connectors/downstream_mcp/{connector['connector_id']}/publish").raise_for_status()
    connector_id = first["connector_id"]
    inventory = f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}"
    before = client.get(inventory).raise_for_status().json()
    response = client.put(f"/api/admin/connectors/downstream_mcp/{connector_id}/configuration", json={
        "configuration": {"auth_mode": "none", "endpoint_url": first["endpoint_url"]},
        "metadata": {field: other[field], "display_name": "Rejected"},
    })
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == conflict_code
    assert client.get(inventory).raise_for_status().json() == before


def test_invalid_configuration_does_not_echo_credentials_or_change_the_connection() -> None:
    client = _client()
    created = client.post("/api/admin/connectors/mcp", json=_payload()).raise_for_status().json()
    connector_id = created["connector_id"]
    response = client.put(
        f"/api/admin/connectors/downstream_mcp/{connector_id}/configuration",
        json={"configuration": {
            "auth_mode": "static_bearer", "endpoint_url": "https://changed.example.test/mcp",
            "header_type": "custom", "bearer_token": "private-replacement",
        }},
    )
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "invalid_configuration_request"}}
    assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json() == created


def test_openapi_exposes_only_canonical_downstream_mcp_routes() -> None:
    client = _client()
    response = client.get('/api/admin/openapi.json')
    assert response.status_code == 200
    paths = response.json()['paths']
    member_path = '/connectors/mcp/{connector_id}'
    assert set(paths[member_path]) == {'patch'}
    assert set(paths["/connector-deletion-reviews"]) == {"post"}
    assert set(paths['/connectors/mcp']) == {'post'}
    assert set(paths['/connectors/inventory']) == {'get'}
    configuration = '/connectors/{connector_kind}/{connector_id}/configuration'
    assert set(paths[configuration]) == {'get', 'put'}
    assert set(paths[f'{configuration}/validations']) == {'post'}
    save = paths[configuration]["put"]
    validate = paths[f"{configuration}/validations"]["post"]
    for operation, kinds in (
        (paths[configuration]["get"], {"native"}),
        (save, {"native", "downstream_mcp"}),
        (validate, {"native", "portable"}),
    ):
        kind = next(parameter["schema"] for parameter in operation["parameters"] if parameter["name"] == "connector_kind")
        allowed = set(kind["enum"]) if "enum" in kind else {kind["const"]}
        assert allowed == kinds
    body = validate["requestBody"]["content"]["application/json"]["schema"]
    native, downstream = save["requestBody"]["content"]["application/json"]["schema"]["anyOf"]
    assert native["properties"] == body["properties"]
    assert "metadata" not in body["properties"]
    assert downstream["required"] == ["configuration"]
    assert not downstream["additionalProperties"]
    assert set(downstream["properties"]) == {"configuration", "metadata"}
    assert downstream["properties"]["configuration"]["additionalProperties"] == {"type": "string"}
    metadata = downstream["properties"]["metadata"]
    assert metadata["minProperties"] == 1
    assert not metadata["additionalProperties"]
    assert set(metadata["properties"]) == {"display_name", "public_path", "capability_description", "tool_name_prefix"}
    assert body["required"] == ["configuration"]
    assert not body["additionalProperties"]
    scalar = body["properties"]["configuration"]["additionalProperties"]
    assert {item["type"] for item in scalar["anyOf"]} == {"string", "integer", "number", "boolean"}
    assert save["responses"]["200"] == paths[configuration]["get"]["responses"]["200"]
    components = response.json()["components"]["schemas"]
    for operation in (paths[configuration]["get"], save, validate):
        for status, model in (("409", "ConfigurationConflictResponse"), ("422", "ConfigurationValidationResponse")):
            documented = operation["responses"][status]["content"]["application/json"]["schema"]
            assert documented == {"$ref": f"#/components/schemas/{model}"}
    invalid = components["ConfigurationValidationResponse"]["properties"]["detail"]["anyOf"]
    assert {item.get("$ref", item.get("type")) for item in invalid} == {
        "#/components/schemas/InvalidConfiguration", "#/components/schemas/PortableFieldError",
        "#/components/schemas/DownstreamMcpErrorDetail", "array",
    }
    assert "configuration_changed" in components["ConfigurationStateConflict"]["properties"]["code"]["enum"]
    assert "invalid_configuration_request" in components["InvalidConfiguration"]["properties"]["code"]["enum"]

@pytest.mark.asyncio
async def test_new_connector_immediately_exposes_probed_catalog() -> None:
    client = _client()
    created = client.post('/api/admin/connectors/mcp', json=_payload())
    connector_id = created.json()['connector_id']
    response = client.get(f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools')
    assert response.status_code == 200
    assert response.json()['discovered_at'] is not None
    assert response.json()['tools'] == []
    assert created.json()['health']['status'] == 'healthy'

@pytest.mark.asyncio
async def test_create_rejects_redirect_with_static_credentials() -> None:
    client = _client(canonical_endpoint_url='https://example.test/mcp/')
    response = client.post('/api/admin/connectors/mcp', json=_payload())
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "unsafe_redirect"


@pytest.mark.asyncio
async def test_anonymous_create_persists_canonical_endpoint_returned_by_probe() -> None:
    client = _client(canonical_endpoint_url='https://example.test/mcp/')
    payload = _payload()
    payload["configuration"] = {"auth_mode": "none", "endpoint_url": "https://example.test/mcp"}
    response = client.post('/api/admin/connectors/mcp', json=payload)
    assert response.status_code == 201
    assert response.json()['endpoint_url'] == 'https://example.test/mcp/'
    connector_id = response.json()['connector_id']
    persisted = client.get(f'/api/admin/connectors/inventory/downstream_mcp/{connector_id}')
    assert persisted.json()['endpoint_url'] == 'https://example.test/mcp/'

@pytest.mark.asyncio
async def test_list_and_detail_discriminate_system_and_overridden_capability_descriptions() -> None:
    client = _client()
    created = client.post('/api/admin/connectors/mcp', json=_payload())
    connector_id = created.json()['connector_id']
    system_detail = client.get(f'/api/admin/connectors/inventory/downstream_mcp/{connector_id}').json()
    assert system_detail['capability_description_override'] == {'state': 'system', 'revision': 0}
    override_response = client.patch(f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=description', json={'operations': [{'operation': 'set_capability_description', 'description': 'Custom downstream capability', 'expected_revision': 0}]})
    assert override_response.status_code == 200
    expected_override = {'state': 'overridden', 'description': 'Custom downstream capability', 'revision': 1}
    detail = client.get(f'/api/admin/connectors/inventory/downstream_mcp/{connector_id}').json()
    connector_list = client.get('/api/admin/connectors/inventory?kind=downstream_mcp').json()["items"][0]
    assert detail['capability_description_override'] == expected_override
    assert detail['authorization_mode'] == 'shared'
    assert set(detail) == {'authorization_mode', 'connector_id', 'display_name', 'tool_name_prefix', 'icon_url', 'capability_description', 'base_capability_description', 'effective_capability_description', 'capability_description_override', 'endpoint_url', 'public_path', 'public_url', 'auth_mode', 'header_type', 'custom_header_name', 'credential_configured', 'publication_status', 'health'}
    assert set(connector_list['connectors'][0]) == {'authorization_mode', 'id', 'display_name', 'icon_url', 'auth_mode', 'publication_status', 'health'}
    assert 'capability_description_override' not in connector_list['connectors'][0]

def _deletion_client() -> tuple[TestClient, ConnectorApiDependencyFactories]:
    settings = APISettings(runtime={"profile": "local", "auth": "dev"}, connector_store={"type": "inmemory"}, admin_authentication={"mode": "simulation", "simulated_admin": True})
    factories = ConnectorApiDependencyFactories.from_settings(settings, create_inmemory_runtime(), [])
    app = create_app_with_dependency_factories(factories)
    _install_probe(app, _probe((DownstreamConnectorValidationSucceeded(),), "https://example.test/mcp", DiscoveredCapabilities(tools=())))
    return TestClient(app, base_url=settings.endpoints.site_base_url), factories


async def _grant(factories: ConnectorApiDependencyFactories, connector_id: str) -> None:
    store = await factories.group_permission_store.create()
    await store.update_group_permissions(UpdateGroupPermissionsRequest(
        "operators", (ConnectorPermissionUpdate(connector_id, "enabled"),), (),
    ))


@pytest.mark.asyncio
async def test_delete_with_permission_grants_preserves_connector_and_override() -> None:
    client, factories = _deletion_client()
    created = client.post('/api/admin/connectors/mcp', json=_payload())
    assert created.status_code == 201
    connector_id = created.json()['connector_id']
    override_path = f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=description'
    assert client.patch(override_path, json={'operations': [{
        'operation': 'set_capability_description', 'description': 'Keep this override', 'expected_revision': 0,
    }]}).status_code == 200
    await _grant(factories, connector_id)
    refused = DeletionReviewHttp(client, "downstream_mcp", connector_id, {}).prepare()

    assert refused.status_code == 409
    assert refused.json() == {"detail": {"code": "connector_has_grants"}}
    assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json()['capability_description_override'] == {
        'state': 'overridden', 'description': 'Keep this override', 'revision': 1,
    }


@pytest.mark.parametrize('connector_exists', [True, False])
@pytest.mark.asyncio
async def test_only_completed_deletion_removes_description_override(connector_exists: bool) -> None:
    client, factories = _deletion_client()
    connector_id = 'missing'
    if connector_exists:
        created = client.post('/api/admin/connectors/mcp', json=_payload())
        assert created.status_code == 201
        connector_id = created.json()['connector_id']
    await factories.persistence_runtime.readiness.ensure_ready()
    overrides = await factories.connector_capability_description_override_store.create()
    key = ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id=connector_id)
    await overrides.set(SetCapabilityDescriptionOverride(key=key, description="Delete this", expected_revision=0))
    review = DeletionReviewHttp(client, "downstream_mcp", connector_id, {})
    if connector_exists:
        review.complete()
        assert (await overrides.get(key)).revision == 0
    else:
        assert review.prepare().status_code == 404
        assert (await overrides.get(key)).revision == 1


@pytest.mark.asyncio
async def test_creation_compensation_preserves_concurrent_description_override() -> None:
    client, factories = _deletion_client()
    await factories.persistence_runtime.readiness.ensure_ready()
    saved = await factories.connector_capability_description_override_store.create()
    overrides = AsyncMock(spec=ConnectorCapabilityDescriptionOverrideStore)

    async def concurrent_override(command: SetCapabilityDescriptionOverride) -> OverriddenCapabilityDescription:
        await saved.set(command.model_copy(update={"description": "Another administrator"}))
        raise ValueError("override changed")

    overrides.set.side_effect = concurrent_override
    admin_app = cast(FastAPI, next(route.app for route in client.app.routes if route.path == "/api/admin"))
    admin_app.dependency_overrides[get_connector_capability_description_override_store] = lambda: overrides
    payload = _payload()
    payload["capability_description_override"] = {"state": "overridden", "description": "Initial description"}
    response = client.post("/api/admin/connectors/mcp", json=payload)
    assert response.status_code == 422
    key = overrides.set.await_args.args[0].key
    assert (await saved.get(key)).description == "Another administrator"
    assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{key.connector_id}").status_code == 200


@pytest.mark.parametrize('granted', [True, False])
def test_create_reports_when_override_failure_leaves_connector_behind(granted: bool) -> None:
    client, factories = _deletion_client()
    overrides = AsyncMock(spec=ConnectorCapabilityDescriptionOverrideStore)

    async def fail_override(command: SetCapabilityDescriptionOverride) -> OverriddenCapabilityDescription:
        if granted:
            await _grant(factories, command.key.connector_id)
        raise ValueError('private write failure')

    overrides.set.side_effect = fail_override
    admin_app = cast(FastAPI, next(route.app for route in client.app.routes if route.path == '/api/admin'))
    admin_app.dependency_overrides[get_connector_capability_description_override_store] = lambda: overrides
    payload = _payload()
    payload['capability_description_override'] = {'state': 'overridden', 'description': 'Custom description'}

    response = client.post('/api/admin/connectors/mcp', json=payload)

    assert response.status_code == (409 if granted else 422)
    assert 'private write failure' not in response.text
    overrides.set.assert_awaited_once()
    overrides.delete.assert_not_awaited()
    connector_id = overrides.set.await_args.args[0].key.connector_id
    connectors = client.get('/api/admin/connectors/inventory?kind=downstream_mcp').json()["items"][0]['connectors']
    assert [connector['id'] for connector in connectors] == ([connector_id] if granted else [])
    detail = response.json()['detail']
    if granted:
        assert detail == {
            'code': 'downstream_connector_grants_conflict',
            'message': 'Remove connector permission grants before deletion.',
            'phase': 'permission',
            'retryable': False,
            'context': {'connector_id': connector_id, 'affected_group_ids': ['operators']},
        }
    else:
        assert detail['code'] == 'connector_unavailable'
        assert detail['context'] == {}


@pytest.mark.asyncio
async def test_create_endpoint_not_found_returns_typed_422_and_persists_nothing() -> None:
    client = _client(validation_results=(DownstreamConnectorValidationFailed(code='endpoint_not_found'),))
    response = client.post('/api/admin/connectors/mcp', json=_payload())
    assert response.status_code == 422
    assert response.json()['detail'] == {'code': 'endpoint_not_found', 'message': 'No MCP server was found at that endpoint.', 'phase': 'validation', 'retryable': False, 'context': {}}
    assert client.get('/api/admin/connectors/inventory?kind=downstream_mcp').json() == {"items": [{"kind": "downstream_mcp", "status": "available", "connectors": []}]}

@pytest.mark.parametrize('display_name', ['Alpha', 'Renamed Alpha'])
def test_metadata_patch_succeeds_when_downstream_is_unreachable(display_name: str) -> None:
    with _client(validation_results=(
        DownstreamConnectorValidationSucceeded(),
        DownstreamConnectorValidationFailed(code='unreachable'),
    )) as client:
        created = client.post('/api/admin/connectors/mcp', json=_payload()).json()
        connector_url = f"/api/admin/connectors/mcp/{created['connector_id']}"

        response = client.patch(connector_url, json={'display_name': display_name})

        assert response.status_code == 200
        assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{created['connector_id']}").json()['display_name'] == display_name

@pytest.mark.asyncio
async def test_failed_update_retains_prior_configuration() -> None:
    client = _client(validation_results=(DownstreamConnectorValidationSucceeded(), DownstreamConnectorValidationFailed(code='endpoint_not_found')))
    created = client.post('/api/admin/connectors/mcp', json=_payload()).json()
    response = client.put(f"/api/admin/connectors/downstream_mcp/{created['connector_id']}/configuration", json={"metadata": {"display_name": "Rejected"}, "configuration": {'auth_mode': 'static_bearer', 'endpoint_url': 'https://changed.example.test/mcp', 'bearer_token': 'replacement'}})
    retained = client.get(f"/api/admin/connectors/inventory/downstream_mcp/{created['connector_id']}").json()
    assert response.status_code == 422
    assert response.json()['detail']['code'] == 'endpoint_not_found'
    assert response.headers["Cache-Control"] == "no-store"
    assert "replacement" not in response.text
    assert response.json()['detail']['phase'] == 'validation'
    assert retained['display_name'] == 'Alpha'
    assert retained['endpoint_url'] == 'https://example.test/mcp'

@pytest.mark.asyncio
async def test_create_rejects_client_supplied_connector_id() -> None:
    payload = _payload()
    payload['metadata']['connector_id'] = 'alpha'
    response = _client().post('/api/admin/connectors/mcp', json=payload)
    assert response.status_code == 422

@pytest.mark.asyncio
async def test_admin_authentication_protects_downstream_connector_routes() -> None:
    response = _client(admin=False).get('/api/admin/connectors/inventory?kind=downstream_mcp')
    assert response.status_code == 403

@pytest.mark.parametrize("invalid", ["", None, "**********", "   "])
def test_rejects_ambiguous_token_writes(validation_client: TestClient, invalid: str | None) -> None:
    created = validation_client.post("/api/admin/connectors/mcp", json=_payload()).raise_for_status().json()
    path = f"/api/admin/connectors/downstream_mcp/{created['connector_id']}/configuration"
    response = validation_client.put(path, json={"configuration": {**_payload()["configuration"], "bearer_token": invalid}})
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_configuration_request"}}


def test_shared_credentials_are_replaced_or_explicitly_removed() -> None:
    client = _client()
    created = client.post("/api/admin/connectors/mcp", json=_payload()).raise_for_status().json()
    path = f"/api/admin/connectors/downstream_mcp/{created['connector_id']}/configuration"
    settings = _payload("private-new-token")["configuration"]
    replaced = client.put(path, json={"configuration": settings}).raise_for_status()
    assert "private-new-token" not in replaced.text
    assert replaced.json()["configured_secrets"] == ["bearer_token"]
    anonymous = {"auth_mode": "none", "endpoint_url": created["endpoint_url"]}
    cleared = client.put(path, json={"configuration": anonymous}).raise_for_status().json()
    assert cleared["values"] == anonymous
    assert cleared["configured_secrets"] == []
    assert "revision" not in cleared
    assert client.put(path, json={"configuration": replaced.json()["values"]}).status_code == 422


def test_crud_omitted_bearer_retains_credential() -> None:
    client = _client()
    created = client.post('/api/admin/connectors/mcp', json=_payload())
    assert created.status_code == 201
    connector_id = created.json()['connector_id']
    UUID(connector_id)
    updated = client.patch(f'/api/admin/connectors/mcp/{connector_id}', json={'display_name': 'Updated', 'capability_description': 'Update downstream records'})
    retained_credential = client.put(
        f"/api/admin/connectors/downstream_mcp/{connector_id}/configuration",
        json={"configuration": {"auth_mode": "static_bearer", "endpoint_url": "https://example.test/mcp"}},
    )
    fetched = client.get(f'/api/admin/connectors/inventory/downstream_mcp/{connector_id}')
    assert client.delete(f"/api/admin/connectors/mcp/{connector_id}").status_code == 405
    assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json() == fetched.json()
    assert 'secret' not in created.text
    assert updated.status_code == 200
    assert retained_credential.status_code == 200
    assert retained_credential.headers["Cache-Control"] == "no-store"
    receipt = retained_credential.json()
    assert receipt["configured_secrets"] == ["bearer_token"]
    assert receipt["available_actions"] == ["save"]
    assert receipt["schema"]["properties"]["bearer_token"]["writeOnly"]
    assert receipt["values"] == {
        "auth_mode": "static_bearer", "endpoint_url": "https://example.test/mcp", "header_type": "bearer",
    }
    assert '"secret"' not in retained_credential.text
    assert fetched.json()['credential_configured'] is True
    assert fetched.json()['display_name'] == 'Updated'
    assert fetched.json()['capability_description'] == 'Update downstream records'
    DeletionReviewHttp(client, "downstream_mcp", connector_id, {}).complete()
    assert client.get(f'/api/admin/connectors/inventory/downstream_mcp/{connector_id}').status_code == 404

@pytest.mark.parametrize('endpoint', ['http://example.test/mcp', 'https://user:pass@example.test/mcp', 'not-a-url'])
@pytest.mark.asyncio
async def test_create_rejects_invalid_endpoint_urls(validation_client: TestClient, endpoint: str) -> None:
    payload = _payload()
    payload['configuration']['endpoint_url'] = endpoint
    assert validation_client.post('/api/admin/connectors/mcp', json=payload).status_code == 422

@pytest.mark.asyncio
async def test_duplicate_display_names_are_allowed_but_public_paths_conflict() -> None:
    client = _client()
    assert client.post('/api/admin/connectors/mcp', json=_payload()).status_code == 201
    duplicate_path = client.post('/api/admin/connectors/mcp', json=_payload())
    second_payload = _payload()
    second_payload['metadata']['public_path'] = '/mcp/proxies/alpha-two'
    duplicate_name = client.post('/api/admin/connectors/mcp', json=second_payload)
    assert duplicate_path.status_code == 409
    assert duplicate_path.json()['detail']['code'] == 'public_path_conflict'
    assert duplicate_name.status_code == 201
    assert duplicate_name.json()['display_name'] == 'Alpha'

@pytest.mark.asyncio
async def test_create_rejects_missing_bearer_and_missing_ids_return_not_found() -> None:
    client = _client()
    assert client.post('/api/admin/connectors/mcp', json=_payload('')).status_code == 422
    assert client.get('/api/admin/connectors/inventory/downstream_mcp/missing').status_code == 404
    assert DeletionReviewHttp(client, "downstream_mcp", "missing", {}).prepare().status_code == 404

def _oauth_payload() -> dict[str, Any]:
    return {'metadata': {'display_name': 'OAuth Alpha', 'capability_description': 'Authorize downstream tools', 'public_path': '/mcp/proxies/oauth-alpha'}, 'configuration': {'endpoint_url': 'https://oauth.example.test/mcp', 'auth_mode': 'mcp_oauth'}}

@pytest.mark.asyncio
async def test_create_rejects_removed_mcp_oauth_auth_mode() -> None:
    response = _client().post('/api/admin/connectors/mcp', json=_oauth_payload())
    assert response.status_code == 422

@pytest.mark.asyncio
async def test_publication_requires_successful_discovery_and_unpublish_is_idempotent() -> None:
    client = _client()
    created = client.post('/api/admin/connectors/mcp', json=_payload())
    assert created.status_code == 201
    connector_id = created.json()['connector_id']
    assert client.post(f'/api/admin/connectors/downstream_mcp/{connector_id}/publish').status_code == 409
    response = client.post(f'/api/admin/connectors/downstream_mcp/{connector_id}/unpublish')
    assert response.json()['publication_status'] == 'unpublished'

@pytest.mark.asyncio
async def test_connector_list_exposes_the_discovered_server_icon() -> None:
    client = _client(capabilities=DiscoveredCapabilities(tools=(), server_icons=(DiscoveredServerIcon(src='https://computerlove.tech/icon.png'),)))
    client.post('/api/admin/connectors/mcp', json=_payload())
    response = client.get('/api/admin/connectors/inventory?kind=downstream_mcp')
    assert response.status_code == 200
    assert response.json()["items"][0]['connectors'][0]['icon_url'] == 'https://computerlove.tech/icon.png'

@pytest.mark.asyncio
async def test_connector_lists_discovered_tools_with_persisted_activation_status() -> None:
    client = _client(capabilities=DiscoveredCapabilities(tools=(DiscoveredCapabilityTool(name='echo', title='Echo', description='Echoes the supplied message', input_schema={'type': 'object'}),)))
    created = client.post('/api/admin/connectors/mcp', json=_payload())
    connector_id = created.json()['connector_id']
    activation = client.patch(f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools', json={"operations": [activate("tool", "echo", "enabled")]})
    response = client.get(f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools')
    assert activation.status_code == 200
    assert activation.json() == response.json()
    assert activation.json()['connector_kind'] == 'downstream_mcp'
    assert activation.json()['connector_id'] == connector_id
    assert activation.json()['tools_status'] == 'available'
    assert activation.json()['tools'] == [{
        'name': 'echo', 'title': 'Echo', 'description': 'Echoes the supplied message',
        'input_schema': {'type': 'object'}, 'output_schema': None,
        'activation_status': 'enabled', 'invocation_mode': 'direct', 'policy_revision': 0,
    }]
    assert response.status_code == 200
    assert response.json()['tools'][0]['activation_status'] == 'enabled'
    rejected = client.patch(f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools', json={"operations": [activate("tool", "echo", "disabled"), activate("tool", "missing", "enabled")]})
    retained = client.get(f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools')
    assert rejected.status_code == 404
    assert retained.json()['tools'][0]['activation_status'] == 'enabled'

def test_downstream_mixed_capabilities_preserve_schemas_and_reject_unknown_targets_atomically() -> None:
    schema = {"type": "object", "properties": {"message": {"type": "string"}}}
    client = _client(capabilities=DiscoveredCapabilities(
        tools=(DiscoveredCapabilityTool(
            name="echo", title="Echo", description="Reply", input_schema={"type": "object"}, output_schema=schema,
        ),),
        prompts=(DiscoveredPrompt(name="echo", title="Echo", description="Repeat"),),
        resources=(DiscoveredResource(name="Guide", title="Guide", description="Guide", uri="kb://guide"),),
        resource_templates=(DiscoveredResourceTemplate(
            name="Page", title="Page", description="Page", uri_template="kb://page/{id}",
        ),),
    ))
    connector_id = client.post("/api/admin/connectors/mcp", json=_payload()).json()["connector_id"]
    path = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    response = client.patch(path, json={"operations": [
        activate("tool", "echo", "enabled"), activate("prompt", "echo", "enabled"),
        activate("resource", "kb://guide", "enabled"), activate("resource_template", "kb://page/{id}", "enabled"),
    ]})
    assert response.status_code == 200
    body = response.json()
    assert body["tools"][0]["output_schema"] == schema
    assert body["tools"][0]["activation_status"] == "enabled"
    assert body["prompts"] == [{"name": "echo", "description": "Repeat", "arguments": [], "activation_status": "enabled"}]
    assert {(item["kind"], item["uri"], item["activation_status"]) for item in body["resources"]} == {
        ("resource", "kb://guide", "enabled"), ("resource_template", "kb://page/{id}", "enabled"),
    }
    rejected = client.patch(path + "?include=description", json={"operations": [
        activate("prompt", "echo", "disabled"), invocation_policy("echo", "ask", 0),
        activate("resource", "kb://page/{id}", "disabled"),
    ]})
    assert rejected.status_code == 404
    assert rejected.json() == {"detail": {"code": "capability_not_found"}}
    assert client.get(path).json() == body


def _echo_catalog(server_icons: tuple[DiscoveredServerIcon, ...] = ()) -> DiscoveredCapabilities:
    return DiscoveredCapabilities(
        tools=(DiscoveredCapabilityTool(name='echo', title='Echo', description='Echo', input_schema={'type': 'object'}),),
        server_icons=server_icons,
    )


def _downstream_client_with_tool(
    server_icons: tuple[DiscoveredServerIcon, ...] = (),
) -> tuple[TestClient, str]:
    client = _client(capabilities=_echo_catalog(server_icons))
    connector_id = client.post('/api/admin/connectors/mcp', json=_payload()).json()['connector_id']
    return (client, connector_id)

@pytest.mark.asyncio
async def test_downstream_activation_read_excludes_tools_outside_selected_catalog() -> None:
    client, connector_id = _downstream_client_with_tool()
    store = InMemoryActivationStore()
    for name in ('new-tool', 'echo'):
        await store.set_status(CapabilityRef('downstream_mcp', connector_id, 'tool', name), ActivationStatus.ENABLED)

    admin_app = cast(FastAPI, next(route.app for route in client.app.routes if route.path == '/api/admin'))
    admin_app.dependency_overrides[get_capability_activation_store] = lambda: store

    response = client.get(f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools')

    assert response.status_code == 200
    assert [(tool['name'], tool['activation_status']) for tool in response.json()['tools']] == [('echo', 'enabled')]


@pytest.mark.asyncio
async def test_downstream_activation_route_supports_partial_combined_and_revision_updates() -> None:
    (client, connector_id) = _downstream_client_with_tool()
    path = f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools'
    policy_only = client.patch(path, json={"operations": [invocation_policy("echo", "ask", 0)]})
    activation_only = client.patch(path, json={"operations": [activate("tool", "echo", "enabled")]})
    combined = client.patch(path, json={"operations": [activate("tool", "echo", "disabled"), invocation_policy("echo", "direct", 1)]})
    tool = {
        "name": "echo", "title": "Echo", "description": "Echo", "input_schema": {"type": "object"}, "output_schema": None,
    }
    assert policy_only.json()["tools"] == [{**tool, "activation_status": "disabled", "invocation_mode": "ask", "policy_revision": 1}]
    assert activation_only.json()["tools"] == [{**tool, "activation_status": "enabled", "invocation_mode": "ask", "policy_revision": 1}]
    assert combined.json()["tools"] == [{**tool, "activation_status": "disabled", "invocation_mode": "direct", "policy_revision": 2}]

@pytest.mark.asyncio
async def test_downstream_activation_route_handles_noop_conflict_and_unknown_atomically() -> None:
    (client, connector_id) = _downstream_client_with_tool()
    path = f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools'
    direct = client.patch(path, json={"operations": [invocation_policy("echo", "direct", 0)]})
    stale = client.patch(path, json={"operations": [invocation_policy("echo", "ask", 1)]})
    unknown = client.patch(path, json={"operations": [activate("tool", "echo", "enabled"), invocation_policy("missing", "ask", 0)]})
    assert direct.json()['tools'][0]['policy_revision'] == 0
    assert stale.status_code == 409
    assert stale.json() == {'code': 'invocation_policy_revision_conflict', 'conflicts': [{'tool_id': 'echo', 'expected_revision': 1, 'current_mode': 'direct', 'current_revision': 0}]}
    assert unknown.status_code == 404
    assert unknown.json() == {"detail": {"code": "capability_not_found"}}
    assert client.get(path).json()['tools'][0] == {'name': 'echo', 'title': 'Echo', 'description': 'Echo', 'input_schema': {'type': 'object'}, 'output_schema': None, 'activation_status': 'disabled', 'invocation_mode': 'direct', 'policy_revision': 0}

@pytest.mark.parametrize("item", [
    {"operation": "set_capability_invocation_policy", "capability_kind": "tool", "capability_key": "echo", **fields}
    for fields in ({}, {"mode": "ask"}, {"expected_revision": 0}, {"mode": "ask", "expected_revision": -1})
])
@pytest.mark.asyncio
async def test_downstream_activation_route_rejects_malformed_partial_items(
    capability_client: TestClient, item: dict[str, Any],
) -> None:
    client = capability_client
    connector_id = client.post('/api/admin/connectors/mcp', json=_payload()).raise_for_status().json()['connector_id']
    path = f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools'
    response = client.patch(path, json={"operations": [item]})
    duplicate = client.patch(path, json={"operations": [activate("tool", "echo", "enabled"), activate("tool", "echo", "disabled")]})
    assert response.status_code == 422
    assert duplicate.status_code == 422

@pytest.mark.asyncio
async def test_published_downstream_connector_appears_in_assignable_permission_targets() -> None:
    icon_url = 'https://example.test/icon.png'
    client, connector_id = _downstream_client_with_tool((DiscoveredServerIcon(src=icon_url),))
    publication = client.post(f'/api/admin/connectors/downstream_mcp/{connector_id}/publish')
    activation = client.patch(f'/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools', json={"operations": [activate("tool", "echo", "enabled")]})
    response = client.get('/api/admin/permissions/assignable-targets')
    assert publication.status_code == 200
    assert activation.status_code == 200
    assert response.status_code == 200
    assert response.json() == {'connectors': [{'connector_id': connector_id, 'display_name': 'Alpha', 'icon_url': icon_url}], 'capabilities': [{'connector_id': connector_id, 'capability_kind': 'tool', 'capability_key': 'echo', 'display_name': 'Echo'}]}


def test_failed_rediscovery_then_reconnect_remembers_tool_permissions() -> None:
    client = _client()
    endpoint = "https://example.test/mcp"
    tools = tuple(DiscoveredCapabilityTool(
        name=name, title=name, description=name, input_schema={"type": "object"},
    ) for name in ("enabled", "disabled", "new"))
    initial = ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=tools[:2]), endpoint_url=endpoint)
    recovered = ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=tools), endpoint_url=endpoint)
    probe = ScriptedDownstreamMcpProbe((initial, ProbeFailed(code="timeout"), recovered, recovered))
    admin_app = cast(FastAPI, next(route.app for route in client.app.routes if route.path == "/api/admin"))
    admin_app.dependency_overrides[get_downstream_connector_probe] = lambda: probe
    created = client.post("/api/admin/connectors/mcp", json=_payload())
    assert created.status_code == 201
    path = "/api/admin/connectors/mcp/" + created.json()["connector_id"]
    capabilities = f"/api/admin/connectors/downstream_mcp/{created.json()['connector_id']}/capabilities?include=tools"
    assert client.patch(capabilities, json={"operations": [
        activate("tool", "enabled", "enabled"),
        activate("tool", "disabled", "disabled"),
    ]}).status_code == 200
    failed = client.post(path + "/discoveries")
    assert failed.status_code >= 400
    assert client.get(capabilities).json()["tools"] == []
    for _ in range(2):
        assert client.post(path + "/discoveries").status_code == 200
        states = {tool["name"]: tool["activation_status"] for tool in client.get(capabilities).json()["tools"]}
        assert states == {"enabled": "enabled", "disabled": "disabled", "new": "disabled"}
