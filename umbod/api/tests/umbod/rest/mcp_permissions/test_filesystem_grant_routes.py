import json
from collections.abc import Iterator
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.umbod.core.permissions.connector_grants.service_target import ServiceAdapter, service_registry
from umbod.config import AppConfig
from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens.factory import create_agent_credential_service
from umbod.core.agent_tokens.models import CreateAgent
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceAccessChange, SharedNamespaceView
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry, TargetPolicy
from umbod.core.groups.models import GroupInstance
from umbod.core.persistence import Database
from umbod.rest.authentication.authorization import JwtClaims, JwtVerificationError
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.mcp_permissions.dependencies import (
    get_connector_grant_management,
    get_filesystem_grant_management,
    get_skill_grant_management,
    get_target_exposure_management,
    get_target_registry,
)


_ISSUER = "https://identity.example/exact/"
_TARGETS = "/api/admin/permissions/targets"
_ADMIN = {"Authorization": "Bearer administrator"}
_ROLE = "namespace-operators"


class _Verifier:
    def verify(self, token: str) -> JwtClaims:
        if token not in {"administrator", "member"}:
            raise JwtVerificationError("Unexpected credential")
        roles = [_ROLE] if token == "administrator" else ["umbod-admins"]
        return JwtClaims(claims={"iss": _ISSUER, "sub": token, "roles": roles})


class _FilesystemService(ServiceAdapter):
    policy = TargetPolicy(
        administration="replacement", domains=frozenset({"filesystem"}), opt_in=frozenset({"filesystem"}),
        node_share_control=False,
    )


type FilesystemHttp = tuple[TestClient, FastAPI, Database]


@pytest.fixture
def filesystem_http() -> Iterator[FilesystemHttp]:
    settings = AppConfig(
        runtime={"profile": "production", "auth": "auth0"},
        rest={"metrics_enabled": False}, connector_store={"type": "inmemory"},
        admin_authentication={
            "mode": "jwt", "environment": "production", "jwks_url": "https://identity.example/jwks",
            "membership_claim": "roles", "required_membership": _ROLE,
        },
        oidc={"issuer_url": _ISSUER, "audience": "umbod-api"},
    )
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
    root = create_app_with_dependency_factories(factories, admin_verifier=_Verifier())
    admin = next(route.app for route in root.routes if isinstance(route, Mount) and route.path == "/api/admin")
    with TestClient(root) as client:
        yield client, admin, runtime.database


async def _agent(database: Database, groups: tuple[GroupInstance, ...]) -> str:
    service = create_agent_credential_service(database, AdministratorAccess(_ROLE), registry=DEFAULT_TARGET_REGISTRY)
    issued = await service.create(
        AdministratorPrincipal(memberships=(_ROLE,)),
        CreateAgent(display_name="Worker", memberships=groups, expires_at=NeverExpires.NEVER),
    )
    return issued.metadata.agent_id


def test_group_and_replacement_targets_reject_each_others_write_methods(
    filesystem_http: FilesystemHttp, group_commands: dict[str, dict[str, JsonValue]],
) -> None:
    client, _, database = filesystem_http
    assert client.portal is not None
    group = client.portal.call(register_group_instance, database, "team")
    agent = client.portal.call(_agent, database, ())
    replacements = {
        "connector-grants": {"expected_revision": 0, "direct": []},
        "skill-grants": {"enabled": True, "direct": []},
        "filesystem-grants": {"enabled": True, "direct": [], "node_shares_enabled": True},
        "tool-exposure": {"enabled": True, "overrides": []},
    }
    for domain, body in replacements.items():
        group_url = f"{_TARGETS}/group/{group.instance_id}/{domain}"
        agent_url = f"{_TARGETS}/agent/{agent}/{domain}"
        group_before = client.get(group_url, headers=_ADMIN).raise_for_status().json()
        agent_before = client.get(agent_url, headers=_ADMIN).raise_for_status().json()
        if "etag" in agent_before:
            body = {**body, "expected_etag": agent_before["etag"]}
        for response in (
            client.put(group_url, headers=_ADMIN, json=body),
            client.patch(agent_url, headers=_ADMIN, json=group_commands[domain]),
        ):
            assert response.status_code == 404
            assert response.json() == {"detail": "Permission target not found"}
            assert response.headers["cache-control"] == "no-store"
        assert client.get(group_url, headers=_ADMIN).json() == group_before
        assert client.get(agent_url, headers=_ADMIN).json() == agent_before


def test_verified_editor_sees_sorted_issuer_inventory_and_saves_exact_sources(
    filesystem_http: FilesystemHttp,
) -> None:
    client, _, database = filesystem_http
    assert client.portal is not None
    call = client.portal.call
    group = call(register_group_instance, database, " Ops +% ")
    agent_id = call(_agent, database, (group,))
    create = DatabaseNamespaceRegistry(database).create
    call(create, CreateSharedNamespace(name="Private"), _ISSUER.rstrip("/"))
    reports = call(create, CreateSharedNamespace(
        name="Reports", description="Quarterly",
        access_changes=[NamespaceAccessChange(**group.model_dump(), access="read_write")],
    ), _ISSUER)
    archive = call(create, CreateSharedNamespace(name="Archive"), _ISSUER)
    assert isinstance(reports, SharedNamespaceView) and isinstance(archive, SharedNamespaceView)
    path = f"{_TARGETS}/agent/{agent_id}/filesystem-grants"
    initial = client.get(path, headers=_ADMIN)
    assert initial.status_code == 200
    assert initial.headers["cache-control"] == "no-store"
    etag = initial.json()["etag"]
    first = {
        "namespace_id": str(archive.id), "root_node_id": str(archive.root_node_id),
        "name": "Archive", "description": "", "direct": "none", "inherited": [], "effective": "none",
    }
    second = {
        "namespace_id": str(reports.id), "root_node_id": str(reports.root_node_id),
        "name": "Reports", "description": "Quarterly", "direct": "none", "effective": "none",
        "inherited": [{**group.model_dump(), "access": "read_write"}],
    }
    assert initial.json() == {
        "target": {"kind": "agent", "target_id": agent_id}, "can_edit": True,
        "enabled": False, "requires_opt_in": True, "etag": etag, "namespaces": [first, second],
        "node_shares_enabled": False, "node_share_control": True,
    }
    direct = [{"namespace_id": str(reports.id), "access": "read"}]
    incomplete = {"enabled": True, "expected_etag": etag, "direct": direct}
    missing = client.put(path, headers=_ADMIN, json=incomplete)
    assert missing.status_code == 422
    assert missing.json() == {"detail": "Invalid permission grant"}
    body = {**incomplete, "node_shares_enabled": True}
    for change in ({"actor": "private"}, {"direct": [{"namespace_id": str(uuid4()), "access": "read"}]}):
        invalid = client.put(path, headers=_ADMIN, json={**body, **change})
        assert invalid.status_code == 422
        assert invalid.json() == {"detail": "Invalid permission grant"}
        assert invalid.headers["cache-control"] == "no-store"
    saved = client.put(path, headers=_ADMIN, json=body)
    assert saved.status_code == 200
    assert saved.headers["cache-control"] == "no-store"
    assert saved.json()["etag"] != etag
    assert saved.json() == {
        **initial.json(), "enabled": True, "node_shares_enabled": True, "etag": saved.json()["etag"],
        "namespaces": [first, {**second, "direct": "read", "effective": "read_write"}],
    }
    stale = client.put(path, headers=_ADMIN, json={**body, "direct": []})
    assert stale.status_code == 409
    assert stale.headers["cache-control"] == "no-store"
    assert stale.json() == {"detail": "Reload permissions and repair any stale memberships before retrying"}
    assert client.get(path, headers=_ADMIN).json() == saved.json()


def test_pre_upgrade_save_conflicts_even_when_both_gates_were_off(filesystem_http: FilesystemHttp) -> None:
    client, _, database = filesystem_http
    assert client.portal is not None
    identifier = client.portal.call(_agent, database, ())
    path = f"{_TARGETS}/agent/{identifier}/filesystem-grants"
    before = client.get(path, headers=_ADMIN).json()
    legacy = {
        "target": {"kind": "agent", "target_id": identifier}, "issuer": _ISSUER,
        "enabled": False, "node_shares_enabled": False, "requires_opt_in": True,
        "groups": [], "namespaces": [], "revisions": [],
    }
    old_etag = sha256(json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    body = {"enabled": True, "node_shares_enabled": True, "direct": [], "expected_etag": old_etag}
    assert client.put(path, headers=_ADMIN, json=body).status_code == 409
    assert client.get(path, headers=_ADMIN).json() == before
    saved = client.put(path, headers=_ADMIN, json={**body, "expected_etag": before["etag"]})
    assert saved.status_code == 200
    assert saved.json()["enabled"] and saved.json()["node_shares_enabled"]


def test_catalogue_reflects_restricted_registered_domains(filesystem_http: FilesystemHttp) -> None:
    client, admin, _ = filesystem_http

    def filesystem_registry() -> GrantTargetRegistry:
        return GrantTargetRegistry((_FilesystemService().registration(),))

    admin.dependency_overrides[get_target_registry] = filesystem_registry
    response = client.get(_TARGETS, headers=_ADMIN)

    assert response.status_code == 200
    assert response.json() == {"targets": [{
        "kind": _FilesystemService.kind,
        "administration": "replacement",
        "domains": [{"domain": "filesystem", "requires_opt_in": True}],
    }]}


def test_filesystem_only_registration_isolated_from_same_id_agent(
    filesystem_http: FilesystemHttp,
) -> None:
    client, admin, database = filesystem_http
    assert client.portal is not None
    call = client.portal.call
    identifier = call(_agent, database, ())
    namespace = call(
        DatabaseNamespaceRegistry(database).create, CreateSharedNamespace(name="Shared"), _ISSUER,
    )
    assert isinstance(namespace, SharedNamespaceView)
    adapter = _FilesystemService()
    target = call(adapter.create, database, identifier, ())
    agent = f"{_TARGETS}/agent/{identifier}/filesystem-grants"
    service = f"{_TARGETS}/{target.kind}/{identifier}/filesystem-grants"
    before = client.get(agent, headers=_ADMIN).json()
    assert before["enabled"] is False
    admin.dependency_overrides[get_target_registry] = lambda: service_registry(ServiceAdapter())
    unavailable = client.get(service, headers=_ADMIN)
    assert unavailable.status_code == 404
    assert unavailable.json() == {"detail": "Permission target not found"}
    admin.dependency_overrides[get_target_registry] = lambda: service_registry(adapter)
    initial = client.get(service, headers=_ADMIN).json()
    assert initial["node_share_control"] is False and initial["node_shares_enabled"] is True
    saved = client.put(service, headers=_ADMIN, json={
        "expected_etag": initial["etag"], "enabled": True, "node_shares_enabled": True,
        "direct": [{"namespace_id": str(namespace.id), "access": "read_write"}],
    })
    assert saved.status_code == 200
    assert saved.json()["target"] == target.model_dump()
    assert saved.json()["namespaces"][0]["effective"] == "read_write"
    assert client.get(service, headers=_ADMIN).json() == saved.json()
    assert client.get(agent, headers=_ADMIN).json() == before


@pytest.mark.parametrize(("adapter_type", "domains"), [
    (ServiceAdapter, ("filesystem-grants", "tool-exposure")),
    (_FilesystemService, ("connector-grants", "skill-grants")),
])
def test_unsupported_domains_rejected_before_service_resolution(
    filesystem_http: FilesystemHttp, adapter_type: type[ServiceAdapter], domains: tuple[str, ...],
) -> None:
    client, admin, _ = filesystem_http
    adapter = adapter_type()

    def unexpected_service() -> None:
        raise AssertionError("Unsupported domain reached service resolution")

    admin.dependency_overrides[get_target_registry] = lambda: service_registry(adapter)
    admin.dependency_overrides[get_connector_grant_management] = unexpected_service
    admin.dependency_overrides[get_skill_grant_management] = unexpected_service
    admin.dependency_overrides[get_filesystem_grant_management] = unexpected_service
    admin.dependency_overrides[get_target_exposure_management] = unexpected_service
    target = f"{_TARGETS}/{adapter.kind}/{uuid4().hex}"
    for domain in domains:
        for method in ("GET", "PUT"):
            response = client.request(method, f"{target}/{domain}", headers=_ADMIN)
            assert response.status_code == 404
            assert response.json() == {"detail": "Permission target not found"}
            assert response.headers["cache-control"] == "no-store"


def test_administrator_authorized_before_target_resolution(
    filesystem_http: FilesystemHttp,
) -> None:
    client, admin, _ = filesystem_http
    lookups: list[str] = []

    def unexpected_lookup() -> GrantTargetRegistry:
        lookups.append("registry")
        raise AssertionError("Unexpected registry lookup")

    admin.dependency_overrides[get_target_registry] = unexpected_lookup
    path = f"{_TARGETS}/agent/{uuid4().hex}/filesystem-grants"
    denials = [({}, 401, "Unauthorized"), ({"Authorization": "Bearer member"}, 403, "Forbidden")]
    for headers, status, detail in denials:
        group = f"{_TARGETS}/group/{uuid4().hex}/filesystem-grants"
        for method, endpoint in (("GET", _TARGETS), ("GET", path), ("PUT", path), ("GET", group), ("PATCH", group)):
            response = client.request(method, endpoint, headers=headers, json={"private": True})
            assert response.status_code == status
            assert response.json() == {"detail": detail}
            assert response.headers["cache-control"] == "no-store"
    assert not lookups
