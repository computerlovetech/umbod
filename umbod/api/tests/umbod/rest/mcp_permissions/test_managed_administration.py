import json
from collections.abc import Iterator

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp
from umbod.config import AppConfig
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.callers import (
    LOCAL_SIMULATION_ISSUER, AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity, UnavailableSubject,
)
from umbod.rest.authentication.managed_administration import get_managed_administrator, require_managed_editor
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.main import create_app


_AGENTS = "/api/admin/tokens/agents"
_TARGETS = "/api/admin/permissions/targets/agent"


def _agent_path(client: TestClient) -> str:
    created = client.post(_AGENTS, json={
        "display_name": "Worker", "memberships": [], "expires_at": None,
    })
    return f"{_TARGETS}/{created.json()['metadata']['agent_id']}"


def test_agent_bearer_cannot_use_simulated_administrator_access(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, _, _, _ = admin_permission_http
    path = f"{_agent_path(client)}/connector-grants"
    before = client.get(path).json()
    denied = client.put(
        path, headers={"Authorization": "Bearer umbod_agent_v1_untrusted"},
        json={"expected_revision": before["revision"], "direct": []},
    )
    assert denied.status_code == 401
    assert denied.json() == {"detail": "Unauthorized"}
    assert denied.headers["cache-control"] == "no-store"
    assert client.get(path).json() == before


@pytest.fixture
def semantic_admin() -> Iterator[TestClient]:
    config = AppConfig(
        rest={"metrics_enabled": False}, connector_store={"type": "inmemory"},
        runtime={"profile": "local", "auth": "simulation"},
        admin_authentication={"mode": "jwt"},
        oidc={"issuer_url": "https://identity.example/", "audience": "umbod-api"},
    )
    token = json.dumps({"signature": "trusted", "claims": {
        "sub": "administrator", "groups": ["umbod-admins"], "authentication": "upstream_verified",
    }})
    with TestClient(create_app(config), headers={"Authorization": f"Bearer {token}"}) as client:
        yield client


def test_local_semantic_administrator_can_replace_only_connectors(semantic_admin: TestClient) -> None:
    client = semantic_admin
    target = _agent_path(client)
    connector = f"{target}/connector-grants"
    initial = client.get(connector).json()
    saved = client.put(connector, json={"expected_revision": initial["revision"], "direct": []})
    assert saved.status_code == 200
    assert saved.json()["revision"] == initial["revision"] + 1
    for domain, field in (
        ("skill-grants", "direct"), ("filesystem-grants", "direct"), ("tool-exposure", "overrides"),
    ):
        path = f"{target}/{domain}"
        response = client.get(path)
        assert response.status_code == 200
        before = response.json()
        assert before["can_edit"] is False
        denied = client.put(path, json={
            "expected_etag": before["etag"], "enabled": True, field: [],
            **({"node_shares_enabled": True} if domain == "filesystem-grants" else {}),
        })
        assert denied.status_code == 401
        assert denied.json() == {"detail": "Unauthorized"}
        assert denied.headers["cache-control"] == "no-store"
        assert client.get(path).json() == before


@pytest.fixture
def simulated_admin() -> tuple[AppConfig, AdministratorPrincipal, CallerContext]:
    config = AppConfig(
        runtime={"profile": "local", "auth": "simulation"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
    )
    authentication = config.admin_authentication
    admin = AdministratorPrincipal(memberships=(authentication.required_membership,))
    caller = CallerContext(
        authentication=AuthenticationProvenance.LOCAL_SIMULATION,
        subject=SubjectIdentity(
            issuer=DeclaredIssuer(value=LOCAL_SIMULATION_ISSUER), subject=authentication.simulated_user_id,
        ),
    )
    assert require_managed_editor(get_managed_administrator(admin, caller, config)) == admin
    return config, admin, caller


@pytest.mark.parametrize(("profile", "auth", "mode"), [
    ("production", "simulation", "jwt"),
    ("local", "auth0", "jwt"),
    ("local", "simulation", "simulation"),
])
def test_semantic_administrator_requires_local_simulation_with_jwt(
    profile: str, auth: str, mode: str,
) -> None:
    config = AppConfig(admin_authentication={"mode": "jwt"})
    admin = AdministratorPrincipal(memberships=(config.admin_authentication.required_membership,))
    caller = CallerContext(
        authentication=AuthenticationProvenance.LOCAL_SEMANTIC, subject=UnavailableSubject(kind="unavailable"),
    )
    assert not get_managed_administrator(admin, caller, config).can_edit_opt_ins
    changed = config.model_copy(update={
        "runtime": config.runtime.model_copy(update={"profile": profile, "auth": auth}),
        "admin_authentication": config.admin_authentication.model_copy(update={"mode": mode}),
    })
    with pytest.raises(HTTPException) as denied:
        get_managed_administrator(admin, caller, changed)
    assert (denied.value.status_code, denied.value.detail) == (401, "Unauthorized")


@pytest.mark.parametrize("provenance", [
    AuthenticationProvenance.LOCAL_TEST,
    AuthenticationProvenance.MANAGED_CREDENTIAL,
    AuthenticationProvenance.UNAVAILABLE,
    AuthenticationProvenance.LOCAL_SIMULATION,
])
def test_administrator_claims_without_eligible_caller_cannot_replace_connectors(
    simulated_admin: tuple[AppConfig, AdministratorPrincipal, CallerContext], provenance: AuthenticationProvenance,
) -> None:
    config, admin, _ = simulated_admin
    caller = CallerContext(authentication=provenance, subject=UnavailableSubject(kind="unavailable"))
    with pytest.raises(HTTPException) as denied:
        get_managed_administrator(admin, caller, config)
    assert (denied.value.status_code, denied.value.detail) == (401, "Unauthorized")


@pytest.mark.parametrize(("runtime", "authentication"), [
    ({"profile": "production"}, {}),
    ({}, {"simulated_admin": False}),
    ({}, {"simulated_user_id": "different-user"}),
])
def test_simulation_requires_matching_local_administrator_even_with_admin_claims(
    simulated_admin: tuple[AppConfig, AdministratorPrincipal, CallerContext],
    runtime: dict[str, str],
    authentication: dict[str, object],
) -> None:
    config, admin, caller = simulated_admin
    changed = config.model_copy(update={
        "runtime": config.runtime.model_copy(update=runtime),
        "admin_authentication": config.admin_authentication.model_copy(update=authentication),
    })
    with pytest.raises(HTTPException) as denied:
        get_managed_administrator(admin, caller, changed)
    assert (denied.value.status_code, denied.value.detail) == (401, "Unauthorized")


def test_missing_caller_context_prevents_managed_replacement(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, app, _, _ = admin_permission_http
    path = f"{_agent_path(client)}/skill-grants"
    before = client.get(path).json()

    def missing_caller(request: Request) -> CallerContext:
        del request.state.caller_context
        return get_caller_context(request)

    app.dependency_overrides[get_caller_context] = missing_caller
    denied = client.put(path, json={"expected_etag": before["etag"], "enabled": True, "direct": []})
    assert denied.status_code == 401
    assert denied.headers["cache-control"] == "no-store"
    del app.dependency_overrides[get_caller_context]
    assert client.get(path).json() == before
