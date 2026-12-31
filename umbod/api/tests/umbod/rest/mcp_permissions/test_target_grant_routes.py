from contextlib import closing
from unittest.mock import create_autospec

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from tests.persistence_runtime import create_inmemory_runtime
from tests.umbod.core.permissions.connector_grants.service_target import ServiceAdapter
from tests.support.connector_permissions import register_group_with_grants
from tests.support.explicit_group_grants import register_group_instance
from tests.support.skill_grant_persistence import publish_skills
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.umbod.rest.mcp_permissions.assignable_support import (
    AdminPermissionHttp,
    discover_shared_tools,
)
from umbod.config import AppConfig
from umbod.core.activation import ActivationStatus, CapabilityActivationState, CapabilityRef
from umbod.core.callers import (
    LOCAL_DEVELOPMENT_ISSUER, AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity,
)
from umbod.core.filesystem.namespaces import CreateSharedNamespace, SharedNamespaceView
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry
from umbod.core.groups.target import GROUP_IDENTITY
from umbod.core.identity.agent_target import AGENT_IDENTITY
from umbod.core.permissions import ConnectorCapabilityRef
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.infrastructure import AppPersistenceRuntime
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.mcp_permissions.dependencies import get_connector_grant_management, get_target_registry

BASE = "/api/admin/tokens/agents"
TARGETS = "/api/admin/permissions/targets"
PERMISSIONS = f"{TARGETS}/agent"
GROUP = "agent-readers"


def _create_agent(client: TestClient, memberships: list[dict[str, str]]) -> dict[str, object]:
    response = client.post(BASE, json={
        "display_name": "Worker", "memberships": memberships, "expires_at": None,
    })
    return response.json()["metadata"]


def test_simulated_administrator_receives_only_sorted_permission_policies(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, app, _, _ = admin_permission_http
    registry = GrantTargetRegistry((ServiceAdapter().registration(), AGENT_IDENTITY.target, GROUP_IDENTITY.target))

    def fixed_registry() -> GrantTargetRegistry:
        return registry

    app.dependency_overrides[get_target_registry] = fixed_registry
    response = client.get(TARGETS)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    domains = ("connectors", "filesystem", "skills", "tool_exposure")
    assert response.json() == {"targets": [
        {
            "kind": "agent", "administration": "replacement",
            "domains": [{"domain": name, "requires_opt_in": name != "connectors"} for name in domains],
        },
        {
            "kind": "group", "administration": "group_instance",
            "domains": [{"domain": name, "requires_opt_in": False} for name in domains],
        },
        {
            "kind": "service_test", "administration": "replacement",
            "domains": [
                {"domain": "connectors", "requires_opt_in": False},
                {"domain": "skills", "requires_opt_in": True},
            ],
        },
    ]}


def test_catalogue_registry_failure_is_sanitized(admin_permission_http: AdminPermissionHttp) -> None:
    client, app, _, _ = admin_permission_http

    def failing_registry() -> GrantTargetRegistry:
        raise RuntimeError("sensitive-input")

    app.dependency_overrides[get_target_registry] = failing_registry
    response = client.get(TARGETS)

    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "Grant request failed"}


def test_grant_requests_redact_invalid_paths_and_bodies(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, _, _, _ = admin_permission_http
    metadata = _create_agent(client, [])
    path = f"{PERMISSIONS}/{metadata['agent_id']}/connector-grants"
    for response in (
        client.get(f"{PERMISSIONS}/sensitive-input/connector-grants"),
        client.put(path, json={"expected_revision": True, "direct": []}),
        client.put(path, json={"expected_revision": 0, "direct": [{"token": "sensitive-input"}]}),
    ):
        assert response.status_code == 422
        assert response.json() == {"detail": "Invalid permission grant"}
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_missing_agent_and_retired_token_routes(
    admin_permission_http: AdminPermissionHttp, method: str,
) -> None:
    client, _, _, _ = admin_permission_http
    body = {"expected_revision": 0, "direct": []}
    missing_path = f"{PERMISSIONS}/{'0' * 32}/connector-grants"
    missing = client.request(method, missing_path, json=body)
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Permission target not found"}
    assert missing.headers["cache-control"] == "no-store"
    metadata = _create_agent(client, [])
    retired_path = f"{BASE}/{metadata['agent_id']}/connector-grants"
    assert client.request(method, retired_path, json=body).status_code == 404
    previous = f"/api/admin/permissions/agents/{metadata['agent_id']}/connector-grants"
    assert client.request(method, previous, json=body).status_code == 404


def test_unexpected_connector_replacement_failure_is_sanitized(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, app, _, _ = admin_permission_http
    agent_id = _create_agent(client, [])["agent_id"]
    service = create_autospec(ConnectorGrantManagementService, instance=True)
    service.replace.side_effect = RuntimeError("sensitive-input")

    def failing_service() -> ConnectorGrantManagementService:
        return service

    app.dependency_overrides[get_connector_grant_management] = failing_service
    response = client.put(
        f"{PERMISSIONS}/{agent_id}/connector-grants", json={"expected_revision": 0, "direct": []},
    )

    service.replace.assert_awaited_once()
    assert response.status_code == 500
    assert response.json() == {"detail": "Grant request failed"}
    assert response.headers["cache-control"] == "no-store"
    assert "sensitive-input" not in response.text


class FailingReadiness:
    async def ensure_ready(self) -> None:
        raise PersistenceStartupError("sensitive-input")


@pytest.mark.parametrize("domain", ["connector-grants", "tool-exposure", "filesystem-grants"])
def test_readiness_failure_is_sanitized(domain: str) -> None:
    settings = AppConfig(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={
            "mode": "simulation", "environment": "development", "simulated_admin": True,
        },
    )
    runtime = AppPersistenceRuntime(create_inmemory_runtime().database, FailingReadiness())
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
    with closing(TestClient(create_app_with_dependency_factories(factories))) as client:
        response = client.get(f"{PERMISSIONS}/{'0' * 32}/{domain}")

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "Grant storage unavailable"}


async def _publish_echo(factories: ConnectorApiDependencyFactories) -> None:
    publishing = await factories.connector_publishing_store.create()
    await publishing.publish_connector("test")
    activation = await factories.capability_activation_store.create()
    await activation.set_statuses((CapabilityActivationState(
        ref=CapabilityRef(
            connector_kind="downstream_mcp", connector_id="test",
            capability_kind="tool", capability_key="echo",
        ),
        activation_status=ActivationStatus.ENABLED,
    ),))


def test_grants_use_only_assignable_capabilities_and_independent_revision(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, _, factories, _ = admin_permission_http
    discover_shared_tools(client, factories.persistence_runtime)
    assert client.portal is not None
    client.portal.call(_publish_echo, factories)
    membership = client.portal.call(
        register_group_with_grants, factories.persistence_runtime.database, GROUP, ("test",), (ConnectorCapabilityRef("test", "tool", "echo"),),
    ).model_dump()
    metadata = _create_agent(client, [membership])
    agent_id = metadata["agent_id"]
    path = f"{PERMISSIONS}/{agent_id}/connector-grants"
    echo = {"connector_id": "test", "capability_kind": "tool", "capability_key": "echo"}
    initial = client.get(path)
    assert initial.status_code == 200
    assert initial.headers["cache-control"] == "no-store"
    assert initial.json() == {
        "target": {"kind": "agent", "target_id": agent_id}, "revision": 0, "direct": [],
        "inherited": [{**membership, "capabilities": [echo]}],
    }
    request = {"direct": [echo], "expected_revision": 0}
    forged = client.put(path, json={**request, "inherited": []})
    assert forged.status_code == 422
    assert forged.json() == {"detail": "Invalid permission grant"}
    assert forged.headers["cache-control"] == "no-store"
    invalid = client.put(path, json={
        **request, "direct": [echo, {**echo, "capability_key": "get_default_response"}],
    })
    assert invalid.status_code == 422
    assert invalid.json() == {"detail": "Invalid permission grant"}
    assert invalid.headers["cache-control"] == "no-store"
    assert client.get(path).json() == initial.json()

    saved = client.put(path, json=request)

    assert saved.status_code == 200
    assert saved.headers["cache-control"] == "no-store"
    assert saved.json() == {**initial.json(), "direct": [echo], "revision": 1}
    conflict = client.put(path, json={**request, "direct": []})
    assert conflict.status_code == 409
    assert conflict.headers["cache-control"] == "no-store"
    assert conflict.json() == {"detail": "Reload permissions and repair any stale memberships before retrying"}
    assert client.get(path).json() == saved.json()
    assert client.get(BASE).json() == [metadata]


def test_unregistered_kind_never_falls_back_to_group_or_agent_routes(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, app, factories, _ = admin_permission_http
    assert client.portal is not None
    group = client.portal.call(register_group_instance, factories.persistence_runtime.database, GROUP)
    app.dependency_overrides[get_caller_context] = _verified_caller
    for domain in ("connector-grants", "skill-grants", "tool-exposure", "filesystem-grants"):
        path = f"/api/admin/permissions/targets/unregistered/{group.instance_id}/{domain}"
        response = client.get(path)
        assert response.status_code == 404
        assert response.json() == {"detail": "Permission target not found"}
        assert response.headers["cache-control"] == "no-store"
    exposure = f"/api/admin/permissions/targets/unregistered/{group.instance_id}/tool-exposure"
    rejected = client.put(exposure, json={"expected_etag": "a" * 64, "enabled": True, "overrides": []})
    assert rejected.status_code == 404
    assert rejected.json() == {"detail": "Permission target not found"}
    assert rejected.headers["cache-control"] == "no-store"
    patch = client.patch(exposure, json={"provider_key": "internal:filesystem", "expected_revision": 0, "mode": "direct"})
    assert patch.status_code == 404
    assert patch.json() == {"detail": "Permission target not found"}


def test_simulated_admin_can_assign_published_skills(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, _, factories, _ = admin_permission_http
    assert client.portal is not None
    database = factories.persistence_runtime.database
    source = client.portal.call(configure_skill_source, database)
    client.portal.call(publish_skills, DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "approved", "triage")
    skill = {"source_id": str(source.id), "name": "triage"}
    path = f"{PERMISSIONS}/{_create_agent(client, [])['agent_id']}/skill-grants"
    saved = _replace_simulated_assignments(client, path, skill)
    assert saved.json()["direct"] == [skill]
    assert saved.json()["effective"] == [skill]


def test_simulated_admin_can_assign_shared_namespaces(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, _, factories, _ = admin_permission_http
    assert client.portal is not None
    namespace = client.portal.call(
        DatabaseNamespaceRegistry(factories.persistence_runtime.database).create,
        CreateSharedNamespace(name="Reports"), LOCAL_DEVELOPMENT_ISSUER,
    )
    assert isinstance(namespace, SharedNamespaceView)
    assignment = {"namespace_id": str(namespace.id), "access": "read"}
    path = f"{PERMISSIONS}/{_create_agent(client, [])['agent_id']}/filesystem-grants"
    saved = _replace_simulated_assignments(client, path, assignment)
    assert saved.json()["namespaces"][0]["direct"] == "read"
    assert saved.json()["namespaces"][0]["effective"] == "read"


def _replace_simulated_assignments(
    client: TestClient, path: str, assignment: dict[str, str],
) -> Response:
    initial = client.get(path)
    assert initial.status_code == 200
    assert initial.headers["cache-control"] == "no-store"
    assert initial.json()["can_edit"] is True
    assert initial.json()["enabled"] is False
    saved = client.put(path, json={
        "expected_etag": initial.json()["etag"], "enabled": True, "direct": [assignment],
        **({"node_shares_enabled": False} if path.endswith("/filesystem-grants") else {}),
    })
    assert saved.status_code == 200
    assert saved.headers["cache-control"] == "no-store"
    assert saved.json()["enabled"] is True
    assert saved.json()["can_edit"] is True
    persisted = client.get(path)
    assert persisted.headers["cache-control"] == "no-store"
    assert persisted.json() == saved.json()
    return saved


def _verified_caller() -> CallerContext:
    return CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(
            issuer=DeclaredIssuer(value="https://identity.example.com/"), subject="administrator",
        ),
    )


@pytest.mark.parametrize("verified", [True, False], ids=["verified", "local-simulation"])
def test_exposure_replacement_returns_exact_evidence_and_rejects_stale_writes(
    admin_permission_http: AdminPermissionHttp, verified: bool,
) -> None:
    client, app, factories, _ = admin_permission_http
    discover_shared_tools(client, factories.persistence_runtime)
    assert client.portal is not None
    client.portal.call(_publish_echo, factories)
    database = factories.persistence_runtime.database
    membership = client.portal.call(
        register_group_with_grants, database, GROUP, ("test",), (ConnectorCapabilityRef("test", "tool", "echo"),),
    ).model_dump()
    agent_id = _create_agent(client, [membership])["agent_id"]
    if verified:
        app.dependency_overrides[get_caller_context] = _verified_caller
    path = f"{PERMISSIONS}/{agent_id}/tool-exposure"
    initial = client.get(path)
    assert initial.status_code == 200
    assert initial.headers["cache-control"] == "no-store"
    etag = initial.json()["etag"]
    operation = {
        "operation": "echo", "direct_grant": False, "mode": "direct", "source": "default",
        "groups": [{**membership, "mode": "direct", "inherited_default": True}],
    }
    provider = {
        "provider_key": "connector:test", "display_name": "Test Connector", "available": True,
        "direct_only": False, "default_mode": "direct", "operations": [operation],
    }
    assert initial.json() == {
        "target": {"kind": "agent", "target_id": agent_id}, "etag": etag,
        "enabled": False, "requires_opt_in": True, "can_edit": True,
        "overrides": [], "providers": [provider],
    }

    choices = [{"provider_key": "connector:test", "mode": "deferred"}]
    body = {"expected_etag": etag, "enabled": True, "overrides": choices}
    saved = client.put(path, json=body)
    assert saved.status_code == 200
    assert saved.headers["cache-control"] == "no-store"
    assert saved.json()["etag"] != etag
    assert saved.json() == {
        **initial.json(), "etag": saved.json()["etag"], "enabled": True, "overrides": choices,
        "providers": [{**provider, "operations": [{**operation, "mode": "deferred", "source": "target"}]}],
    }
    stale = client.put(path, json={**body, "overrides": []})
    assert stale.status_code == 409
    assert stale.json() == {"detail": "Reload permissions and repair any stale memberships before retrying"}
    assert stale.headers["cache-control"] == "no-store"
    assert client.get(path).json() == saved.json()


def test_exposure_rejections_hide_request_and_unavailable_inventory(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, app, _, _ = admin_permission_http
    agent_id = _create_agent(client, [])["agent_id"]
    app.dependency_overrides[get_caller_context] = _verified_caller
    path = f"{PERMISSIONS}/{agent_id}/tool-exposure"
    before = client.get(path).json()
    body = {"expected_etag": before["etag"], "enabled": True, "overrides": []}
    unavailable = {"provider_key": "connector:private", "mode": "direct"}
    for change in ({"providers": ["private"]}, {"overrides": [unavailable]}):
        failure = client.put(path, json={**body, **change})
        assert failure.status_code == 422
        assert failure.json() == {"detail": "Invalid permission grant"}
        assert failure.headers["cache-control"] == "no-store"
    assert client.get(path).json() == before
    missing = client.put(f"{PERMISSIONS}/{'0' * 32}/tool-exposure", json=body)
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Permission target not found"}
    assert missing.headers["cache-control"] == "no-store"
