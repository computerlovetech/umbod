import json
from collections.abc import Iterator
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.support.groups import delete_group
from umbod.config import AppConfig
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure import AppPersistenceRuntime
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories

BASE = "/api/admin/tokens/agents"
GROUP = "agent-readers"
ADMIN_MEMBERSHIP = "platform-operator"
ADMIN_CLAIM = "organization_roles"
ACCESS_HEADER = "X-Forwarded-Access-Token"


def _jwt_headers(claims: dict[str, object]) -> dict[str, str]:
    token = json.dumps({"signature": "trusted", "claims": {"sub": "alice", **claims}})
    return {ACCESS_HEADER: "Bearer " + token}


def _expiry(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


@pytest.fixture
def factories(settings: AppConfig) -> ConnectorApiDependencyFactories:
    return ConnectorApiDependencyFactories.from_settings(settings, create_inmemory_runtime())


@pytest.fixture
def membership(client: TestClient, factories: ConnectorApiDependencyFactories) -> dict[str, str]:
    assert client.portal is not None
    group = client.portal.call(register_group_instance, factories.persistence_runtime.database, GROUP)
    return group.model_dump()


def _create_agent(client: TestClient, headers: dict[str, str], **overrides: object) -> Response:
    return client.post(BASE, headers=headers, json={
        "display_name": "Read-only worker", "memberships": [], "expires_at": _expiry(30), **overrides,
    })


@pytest.fixture
def settings() -> AppConfig:
    return AppConfig(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        runtime={"profile": "local", "auth": "simulation"},
        admin_authentication={
            "mode": "jwt", "environment": "local", "simulated_admin": True,
            "jwt_header_name": ACCESS_HEADER, "membership_claim": ADMIN_CLAIM,
            "required_membership": ADMIN_MEMBERSHIP,
        },
        mcp={"permission_group_claim": "groups"},
    )


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return _jwt_headers({ADMIN_CLAIM: ["other", 42, ADMIN_MEMBERSHIP], "groups": [GROUP]})


@pytest.fixture
def client(factories: ConnectorApiDependencyFactories) -> Iterator[TestClient]:
    with TestClient(create_app_with_dependency_factories(factories)) as transport:
        yield transport


class FailingReadiness:
    def __init__(self, failure: Exception) -> None:
        self._failure = failure

    async def ensure_ready(self) -> None:
        raise self._failure


@pytest.mark.parametrize(
    "failure,status,detail",
    [
        (PersistenceStartupError("private startup detail"), 503, "Agent token storage unavailable"),
        (OSError("private OS detail"), 503, "Agent token storage unavailable"),
        (RuntimeError("private programming detail"), 500, "Agent token request failed"),
    ],
)
def test_readiness_errors_return_sanitized_uncached_responses(
    settings: AppConfig, admin_headers: dict[str, str], failure: Exception, status: int, detail: str,
) -> None:
    runtime = AppPersistenceRuntime(create_inmemory_runtime().database, FailingReadiness(failure))
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
    with closing(TestClient(create_app_with_dependency_factories(factories))) as client:
        response = client.get(BASE, headers=admin_headers)

    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert response.headers["Cache-Control"] == "no-store"


def test_administrator_issues_and_rotates_secrets_but_lists_only_metadata(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    created = _create_agent(client, admin_headers)
    assert created.status_code == 201
    issued = created.json()
    assert set(issued) == {"metadata", "token"}
    metadata = issued["metadata"]
    assert set(metadata) == {"agent_id", "display_name", "memberships", "stale_memberships", "revision", "credential_id", "expires_at", "status"}
    assert metadata["memberships"] == []
    assert metadata["stale_memberships"] == []
    assert metadata["revision"] == 1
    assert metadata["status"] == "active"
    assert metadata["display_name"] == "Read-only worker"
    agent_path = f"{BASE}/{metadata['agent_id']}"

    rotated = client.post(agent_path + "/rotate", headers=admin_headers, json={"expires_at": _expiry(60)})
    assert rotated.status_code == 200
    renewed = rotated.json()
    assert set(renewed) == {"metadata", "token"}
    assert renewed["metadata"]["agent_id"] == metadata["agent_id"]
    assert renewed["metadata"]["credential_id"] != metadata["credential_id"]
    assert renewed["metadata"]["expires_at"] != metadata["expires_at"]
    assert renewed["token"] != issued["token"]

    listed = client.get(BASE, headers=admin_headers)
    assert listed.status_code == 200
    assert listed.json() == [renewed["metadata"]]
    assert issued["token"] not in listed.text
    assert renewed["token"] not in listed.text
    assert all(response.headers["cache-control"] == "no-store" for response in (created, rotated, listed))


def test_explicit_null_creation_is_listed_as_active_without_expiry(
    client: TestClient, admin_headers: dict[str, str],
) -> None:

    created = _create_agent(client, admin_headers, expires_at=None)

    assert created.status_code == 201
    metadata = created.json()["metadata"]
    assert metadata["expires_at"] is None
    assert metadata["status"] == "active"
    listed = client.get(BASE, headers=admin_headers)
    assert listed.status_code == 200
    assert listed.json() == [metadata]


def test_rotation_to_explicit_null_replaces_a_finite_expiry(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    created = _create_agent(client, admin_headers)
    assert created.status_code == 201
    original = created.json()["metadata"]
    assert isinstance(original["expires_at"], str)

    rotated = client.post(
        f"{BASE}/{original['agent_id']}/rotate", headers=admin_headers, json={"expires_at": None},
    )

    assert rotated.status_code == 200
    replacement = rotated.json()["metadata"]
    assert replacement["expires_at"] is None
    assert replacement["credential_id"] != original["credential_id"]
    listed = client.get(BASE, headers=admin_headers)
    assert listed.status_code == 200
    assert listed.json() == [replacement]


def test_revoke_reports_already_revoked_and_unknown_credentials_as_not_found(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    created = _create_agent(client, admin_headers)
    assert created.status_code == 201
    agent_id = created.json()["metadata"]["agent_id"]
    revoked = client.delete(f"{BASE}/{agent_id}", headers=admin_headers)
    assert revoked.status_code == 204
    assert revoked.content == b""
    assert revoked.headers["cache-control"] == "no-store"
    for requested_id in (agent_id, "0" * 32):
        response = client.delete(f"{BASE}/{requested_id}", headers=admin_headers)
        assert response.status_code == 404
        assert response.json() == {"detail": "Agent not found"}
        assert response.headers["cache-control"] == "no-store"
    assert client.get(BASE, headers=admin_headers).json()[0]["status"] == "revoked"


def test_delete_removes_only_the_current_revoked_credential_from_later_lists(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    target = _create_agent(client, admin_headers).json()["metadata"]
    other = _create_agent(client, admin_headers, display_name="Other worker").json()["metadata"]
    agent_path = f"{BASE}/{target['agent_id']}"
    assert client.delete(agent_path, headers=admin_headers).status_code == 204
    target_path = f"{agent_path}/credentials/{target['credential_id']}"

    deleted = client.delete(target_path, headers=admin_headers)

    assert deleted.status_code == 204
    assert deleted.content == b""
    assert deleted.headers["cache-control"] == "no-store"
    listed = client.get(BASE, headers=admin_headers)
    assert listed.status_code == 200
    assert listed.json() == [other]
    assert client.delete(target_path, headers=admin_headers).status_code == 404


def test_delete_rejects_the_current_non_revoked_credential(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    target = _create_agent(client, admin_headers).json()["metadata"]

    response = client.delete(
        f"{BASE}/{target['agent_id']}/credentials/{target['credential_id']}",
        headers=admin_headers,
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "Agent credential conflict"}


def test_delete_rejects_a_credential_under_the_wrong_agent(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    target = _create_agent(client, admin_headers).json()["metadata"]
    other = _create_agent(client, admin_headers, display_name="Other worker").json()["metadata"]
    agent_path = f"{BASE}/{target['agent_id']}"
    assert client.delete(agent_path, headers=admin_headers).status_code == 204
    before = client.get(BASE, headers=admin_headers).json()

    response = client.delete(f"{agent_path}/credentials/{other['credential_id']}", headers=admin_headers)

    assert response.status_code == 404
    assert response.json() == {"detail": "Agent not found"}
    assert client.get(BASE, headers=admin_headers).json() == before


@pytest.mark.parametrize("denial", ["missing_membership", "missing_csrf"])
def test_delete_requires_administrator_membership_and_csrf_without_mutation(
    client: TestClient, admin_headers: dict[str, str], denial: str,
) -> None:
    target = _create_agent(client, admin_headers).json()["metadata"]
    agent_path = f"{BASE}/{target['agent_id']}"
    assert client.delete(agent_path, headers=admin_headers).status_code == 204
    headers = (
        _jwt_headers({ADMIN_CLAIM: ["other"], "groups": [GROUP]})
        if denial == "missing_membership"
        else {**admin_headers, "Cookie": "gateway=session"}
    )

    response = client.delete(f"{agent_path}/credentials/{target['credential_id']}", headers=headers)

    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"
    assert client.get(BASE, headers=admin_headers).json() == [{**target, "status": "revoked", "revision": 2}]


@pytest.mark.parametrize("method,path", [
    ("GET", BASE), ("POST", BASE), ("POST", BASE + "/invalid/rotate"),
    ("DELETE", BASE + "/invalid"), ("PUT", BASE + "/invalid"),
])
def test_agent_management_requires_the_configured_admin_claim(
    client: TestClient, method: str, path: str,
) -> None:
    headers = _jwt_headers({ADMIN_CLAIM: ADMIN_MEMBERSHIP, "groups": [ADMIN_MEMBERSHIP]})
    response = client.request(method, path, headers=headers)
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_agent_permissions_require_administrator_access(
    client: TestClient, admin_headers: dict[str, str], method: str,
) -> None:
    metadata = _create_agent(client, admin_headers).json()["metadata"]
    path = f"/api/admin/permissions/targets/agent/{metadata['agent_id']}/connector-grants"
    body = {"expected_revision": 0, "direct": []}
    denied = _jwt_headers({ADMIN_CLAIM: ["other"]})
    for headers, status in (({}, 401), (denied, 403)):
        response = client.request(method, path, headers=headers, json=body)
        assert response.status_code == status
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"detail": "Unauthorized" if status == 401 else "Forbidden"}
    assert client.get(path, headers=admin_headers).json()["revision"] == 0


@pytest.mark.parametrize(("domain", "entries"), [("skill-grants", "direct"), ("tool-exposure", "overrides")])
def test_managed_permissions_require_admin_and_disallow_semantic_edits_and_agent_credentials(
    client: TestClient, admin_headers: dict[str, str], domain: str, entries: str,
) -> None:
    issued = _create_agent(client, admin_headers).json()
    path = f"/api/admin/permissions/targets/agent/{issued['metadata']['agent_id']}/{domain}"
    before = client.get(path, headers=admin_headers)
    assert before.status_code == 200
    request = {"expected_etag": before.json()["etag"], "enabled": True, entries: []}
    denied = _jwt_headers({ADMIN_CLAIM: ["other"]})
    agent = {"Authorization": f"Bearer {issued['token']}"}
    for headers, status in (({}, 401), (agent, 401), (denied, 403)):
        for response in (client.get(path, headers=headers), client.put(path, headers=headers, json=request)):
            assert response.status_code == status
            assert response.headers["cache-control"] == "no-store"
    semantic = client.put(path, headers=admin_headers, json=request)
    assert semantic.status_code == 401
    assert semantic.headers["cache-control"] == "no-store"
    assert client.get(path, headers=admin_headers).json() == before.json()


def test_agent_management_fails_closed_when_admin_authentication_is_disabled(
    settings: AppConfig, admin_headers: dict[str, str],
) -> None:
    settings = settings.model_copy(update={
        "admin_authentication": settings.admin_authentication.model_copy(update={"mode": "disabled"}),
    })
    with TestClient(create_app(settings)) as disabled:
        assert disabled.get("/api/admin/groups").status_code == 200
        for method, path in (("GET", BASE), ("POST", BASE), ("POST", BASE + "/invalid/rotate"), ("DELETE", BASE + "/invalid"), ("GET", "/api/admin/permissions/targets/agent/invalid/connector-grants")):
            response = disabled.request(method, path, headers=admin_headers)
            assert response.status_code == 401
            assert response.headers["cache-control"] == "no-store"


def test_cookie_authenticated_mutations_retain_csrf_protection(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    response = _create_agent(client, {**admin_headers, "Cookie": "gateway=session"})
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("wire_expiry", ["past", "naive", "invalid", "never", "epoch", "overflow"])
def test_issuance_rejects_invalid_expiry_without_echoing_input(
    client: TestClient, admin_headers: dict[str, str], wire_expiry: str,
) -> None:
    expiry = {
        "past": _expiry(-1),
        "naive": "2100-01-01T00:00:00",
        "invalid": "sensitive-input",
        "never": "never",
        "epoch": "4102444800",
        "overflow": "9999-12-31T23:59:59-05:00",
    }[wire_expiry]
    response = _create_agent(client, admin_headers, expires_at=expiry)
    assert response.status_code == 422
    assert response.json() == {"detail": "Expiry must be in the future" if wire_expiry == "past" else "Invalid agent token request"}
    assert response.headers["cache-control"] == "no-store"


def test_creation_requires_an_explicit_expiry_field(
    client: TestClient, admin_headers: dict[str, str],
) -> None:

    response = client.post(
        BASE, headers=admin_headers, json={"display_name": "Read-only worker", "memberships": []},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid agent token request"}


@pytest.mark.parametrize("body", [{}, {"expires_at": "2100-01-01T00:00:00"}, {"expires_at": 4102444800}])
def test_rotation_requires_an_explicit_null_or_timezone_aware_expiry(
    client: TestClient, admin_headers: dict[str, str], body: dict[str, object],
) -> None:
    created = _create_agent(client, admin_headers)
    assert created.status_code == 201
    metadata = created.json()["metadata"]

    response = client.post(f"{BASE}/{metadata['agent_id']}/rotate", headers=admin_headers, json=body)

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid agent token request"}
    assert client.get(BASE, headers=admin_headers).json() == [metadata]


def test_rotation_rejects_past_expiry(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    created = _create_agent(client, admin_headers)
    assert created.status_code == 201
    metadata = created.json()["metadata"]
    response = client.post(
        f"{BASE}/{metadata['agent_id']}/rotate", headers=admin_headers, json={"expires_at": _expiry(-1)},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Expiry must be in the future"}


def test_rotation_rejects_and_redacts_every_field_other_than_expiry(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    response = client.post(
        f"{BASE}/{'0' * 32}/rotate", headers=admin_headers,
        json={"expires_at": _expiry(60), "private-field": "private-value"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid agent token request"}
    assert response.headers["cache-control"] == "no-store"


def test_invalid_agent_id_is_rejected_without_echoing_the_path(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    response = client.delete(f"{BASE}/sensitive-input", headers=admin_headers)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid agent token request"}
    assert response.headers["cache-control"] == "no-store"


def test_unknown_group_and_agent_have_fixed_not_found_responses(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    create_failure = _create_agent(client, admin_headers, memberships=[{"group_id": "unknown-private-group", "instance_id": "0" * 32}])
    rotate_failure = client.post(
        f"{BASE}/{'0' * 32}/rotate", headers=admin_headers, json={"expires_at": _expiry(30)},
    )
    assert create_failure.status_code == rotate_failure.status_code == 404
    assert create_failure.json() == {"detail": "Agent group not found"}
    assert rotate_failure.json() == {"detail": "Agent not found"}
    assert create_failure.headers["cache-control"] == rotate_failure.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("mode", ["jwt", "simulation", "disabled"])
def test_issued_agent_bearer_is_not_a_rest_identity(
    settings: AppConfig, admin_headers: dict[str, str], mode: str,
) -> None:
    rest_settings = settings.model_copy(update={
        "admin_authentication": settings.admin_authentication.model_copy(update={"mode": mode}),
    })
    with ExitStack() as clients:
        rest = clients.enter_context(TestClient(create_app(rest_settings)))
        issuer = clients.enter_context(TestClient(create_app(settings))) if mode == "disabled" else rest
        issuance_headers = {} if mode == "simulation" else admin_headers
        issued = _create_agent(issuer, issuance_headers)
        assert issued.status_code == 201
        bearer = "Bearer " + issued.json()["token"]
        if mode == "simulation":
            assert rest.get(BASE).status_code == 200
            assert rest.get("/api/me/profile").status_code == 200
        paths = (BASE, "/api/admin/groups", "/api/me/profile")
        for path in paths:
            response = rest.get(path, headers={"Authorization": bearer})
            assert response.status_code == 401
            assert response.json() == {"detail": "Unauthorized"}
            assert response.headers["cache-control"] == "no-store"
        assert rest.get("/api/system/health", headers={"Authorization": bearer}).status_code == 200


def test_catalogue_membership_and_revision_checked_updates(
    client: TestClient, admin_headers: dict[str, str], membership: dict[str, str],
) -> None:
    catalogue = client.get("/api/admin/groups", headers=admin_headers)
    assert catalogue.json() == {
        "groups": [{**membership, "label": GROUP, "description": "", "revision": 1}],
    }
    metadata = _create_agent(client, admin_headers).json()["metadata"]
    path = f"{BASE}/{metadata['agent_id']}"
    update = {"display_name": "  Edited  ", "memberships": [membership], "expected_revision": 1}

    saved = client.put(path, headers=admin_headers, json=update)

    assert saved.status_code == 200
    assert saved.headers["cache-control"] == "no-store"
    assert saved.json() == {**metadata, "display_name": "Edited", "memberships": [membership], "revision": 2}
    conflict = client.put(path, headers=admin_headers, json={**update, "memberships": []})
    assert conflict.status_code == 409
    assert conflict.headers["cache-control"] == "no-store"
    assert client.get(BASE, headers=admin_headers).json() == [saved.json()]


def test_recreated_group_requires_explicit_membership_repair(
    client: TestClient, admin_headers: dict[str, str], membership: dict[str, str],
    factories: ConnectorApiDependencyFactories,
) -> None:
    metadata = _create_agent(client, admin_headers, memberships=[membership]).json()["metadata"]
    path = f"{BASE}/{metadata['agent_id']}"
    database = factories.persistence_runtime.database
    assert client.portal is not None
    client.portal.call(delete_group, database, GROUP)
    client.portal.call(register_group_instance, database, GROUP)

    assert client.get(BASE, headers=admin_headers).json() == [{**metadata, "stale_memberships": [membership]}]
    assert client.post(path + "/rotate", headers=admin_headers, json={"expires_at": None}).status_code == 404
    grants = f"/api/admin/permissions/targets/agent/{metadata['agent_id']}/connector-grants"
    for response in (
        client.get(grants, headers=admin_headers),
        client.get(grants.replace("connector-grants", "skill-grants"), headers=admin_headers),
        client.put(grants, headers=admin_headers, json={"expected_revision": 0, "direct": []}),
    ):
        assert response.status_code == 409
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"detail": "Reload permissions and repair any stale memberships before retrying"}
    edit = {"display_name": "Repaired", "expected_revision": 1, "memberships": [membership]}
    assert client.put(path, headers=admin_headers, json=edit).status_code == 404
    repaired = client.put(path, headers=admin_headers, json={**edit, "memberships": []})
    assert repaired.status_code == 200
    assert repaired.json()["stale_memberships"] == []
    assert client.get(grants, headers=admin_headers).json()["inherited"] == []


def test_membership_validation_does_not_disclose_the_body(
    client: TestClient, admin_headers: dict[str, str], membership: dict[str, str],
) -> None:
    for body in ({"group_id": GROUP}, {"memberships": [membership, membership]}, {}):
        failure = client.post(BASE, headers=admin_headers, json={
            "display_name": "private name", "expires_at": None, **body,
        })
        assert failure.status_code == 422
        assert failure.json() == {"detail": "Invalid agent token request"}
    assert client.get(BASE, headers=admin_headers).json() == []


def test_agent_detection_respects_configured_header_precedence(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    issued = _create_agent(client, admin_headers)
    assert issued.status_code == 201
    bearer = "Bearer " + issued.json()["token"]
    valid = admin_headers[ACCESS_HEADER]
    assert client.get(BASE, headers={ACCESS_HEADER: valid, "Authorization": bearer}).status_code == 200
    assert client.get(BASE, headers={ACCESS_HEADER: bearer, "Authorization": valid}).status_code == 401
