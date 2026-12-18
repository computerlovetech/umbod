import json
import re
from collections.abc import Iterator
from pathlib import Path
from time import time
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import JsonValue

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.skill_grant_persistence import preview_skills
from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    preview_skill_snapshot,
)
from umbod.config import AppConfig
from umbod.core.persistence import Database, PersistenceBusyError, PersistenceRuntime
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.sources import PublishedSkillSnapshot
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.rest.authentication.verifiers import ProductionJwksJwtVerifier
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories


_GRANTS = "/api/admin/permissions/skill-grants"
_GROUP_GRANTS = "/api/admin/permissions/group-grants"
_GROUPS = "/api/admin/groups"
_GROUP_INSTANCE = "Group-Instance"
_ISSUER = "https://identity.example/"
_AUDIENCE = "umbod-api"
_WORKSPACE_ORIGIN = "https://workspace.example"
_GROUP_ID = " Team/Operations +% "


def test_simulated_admin_can_read_but_cannot_write_skill_grants(
    runtime: PersistenceRuntime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    settings = AppConfig(
        runtime={"profile": "local", "auth": "dev"},
        rest={"metrics_enabled": False},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
    )
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, ())
    app = create_app_with_dependency_factories(factories)
    group = {"group_id": _GROUP_ID}
    with TestClient(app) as client:
        assert client.post(_GROUPS, json=group).status_code == 204
        catalogue = client.get(_GRANTS, params=group)
        assert catalogue.status_code == 200
        assert _GROUP_INSTANCE not in catalogue.headers
        group_catalogue = client.get(_GROUP_GRANTS, params=group)
        assert group_catalogue.status_code == 200
        response = client.patch(
            _GROUP_GRANTS,
            params=group,
            headers={_GROUP_INSTANCE: group_catalogue.headers[_GROUP_INSTANCE]},
            json=_skill_command("revoke", uuid4()),
        )

    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _authorization(signing_key: rsa.RSAPrivateKey, role: str) -> dict[str, str]:
    token = jwt.encode(
        {
            "iss": _ISSUER,
            "aud": _AUDIENCE,
            "sub": role,
            "groups": [role],
            "exp": int(time()) + 600,
        },
        signing_key,
        algorithm="RS256",
        headers={"kid": "skill-grants"},
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def runtime() -> PersistenceRuntime:
    return create_inmemory_runtime()


@pytest.fixture
def client(
    runtime: PersistenceRuntime,
    signing_key: rsa.RSAPrivateKey,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    settings = AppConfig(
        runtime={"profile": "production", "auth": "auth0"},
        rest={"metrics_enabled": False},
        cors={"origins": [_WORKSPACE_ORIGIN]},
        admin_authentication={
            "mode": "jwt",
            "environment": "production",
            "jwks_url": f"{_ISSUER}jwks",
        },
        oidc={"issuer_url": _ISSUER, "audience": _AUDIENCE},
    )
    verifier = ProductionJwksJwtVerifier(f"{_ISSUER}jwks", _ISSUER, _AUDIENCE)
    public_key = json.loads(
        jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key())
    )
    public_key["kid"] = "skill-grants"
    cache = verifier.jwks_client.jwk_set_cache
    assert cache is not None
    cache.put({"keys": [public_key]})
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, ())
    app = create_app_with_dependency_factories(factories, admin_verifier=verifier)
    with TestClient(app) as transport:
        yield transport


@pytest.fixture
def admin(signing_key: rsa.RSAPrivateKey) -> dict[str, str]:
    return _authorization(signing_key, "umbod-admins")


@pytest.fixture
def registered_group(client: TestClient, admin: dict[str, str]) -> str:
    response = client.post(_GROUPS, json={"group_id": _GROUP_ID}, headers=admin)
    assert response.status_code == 204
    return _GROUP_ID


async def _seed_publication(database: Database) -> UUID:
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database)
    preview = await preview_skill_snapshot(snapshots, source, "private-approved-commit")
    approved = await snapshots.approve_candidate(str(source.id), preview.candidate_id)
    assert isinstance(approved, PublishedSkillSnapshot)
    await preview_skills(snapshots, source, "private-pending-commit", "pending-skill")
    return source.id


@pytest.fixture
def published_skill_source_id(client: TestClient, runtime: PersistenceRuntime) -> UUID:
    assert client.portal is not None
    return client.portal.call(_seed_publication, runtime.database)


def _skill_command(
    operation: str, source_id: UUID, name: str = "triage"
) -> dict[str, JsonValue]:
    return {
        "operation": operation,
        "resource": {"kind": "skill", "source_id": str(source_id), "name": name},
        "action": "use",
    }


def test_verified_admin_with_exact_group_id_receives_only_published_skill_metadata(
    client: TestClient,
    admin: dict[str, str],
    published_skill_source_id: UUID,
    registered_group: str,
) -> None:
    response = client.get(_GRANTS, params={"group_id": registered_group}, headers=admin)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers[_GROUP_INSTANCE])
    assert response.json() == {
        "group_id": registered_group,
        "items": [
            {
                "source_id": str(published_skill_source_id),
                "source_label": "Team skills",
                "name": "triage",
                "description": "Triage new issues.",
                "granted": False,
            }
        ],
    }


@pytest.mark.parametrize("role,status", [("", 401), ("member", 403)])
def test_unverified_or_non_admin_cannot_read_skill_grants(
    client: TestClient,
    signing_key: rsa.RSAPrivateKey,
    registered_group: str,
    role: str,
    status: int,
) -> None:
    headers = _authorization(signing_key, role) if role else {}

    response = client.get(
        _GRANTS, params={"group_id": registered_group}, headers=headers
    )

    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    assert _GROUP_INSTANCE not in response.headers


def test_registered_group_without_publications_returns_empty_catalogue(
    client: TestClient,
    admin: dict[str, str],
    registered_group: str,
) -> None:
    response = client.get(_GRANTS, params={"group_id": registered_group}, headers=admin)

    assert response.status_code == 200
    assert response.json() == {"group_id": registered_group, "items": []}
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers[_GROUP_INSTANCE])


def test_group_id_is_not_trimmed_to_match_a_registered_group(
    client: TestClient,
    admin: dict[str, str],
    registered_group: str,
) -> None:
    response = client.get(
        _GRANTS, params={"group_id": registered_group.strip()}, headers=admin
    )

    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "no-store"
    assert _GROUP_INSTANCE not in response.headers
    assert response.json() == {"detail": {"code": "group_not_found"}}


@pytest.mark.parametrize("params", [{}, {"group_id": ""}, {"group_id": " \t"}])
def test_missing_or_blank_group_id_returns_safe_validation_failure(
    client: TestClient,
    admin: dict[str, str],
    params: dict[str, str],
) -> None:
    response = client.get(_GRANTS, params=params, headers=admin)

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert _GROUP_INSTANCE not in response.headers
    detail = response.json()["detail"]
    assert detail["code"] == "validation_error"
    assert [issue["path"] for issue in detail["issues"]] == ["query.group_id"]


@pytest.mark.parametrize("failure", ["read", "readiness"])
def test_storage_failure_is_reported_without_internal_details(
    client: TestClient,
    admin: dict[str, str],
    runtime: PersistenceRuntime,
    registered_group: str,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    if failure == "readiness":
        monkeypatch.setattr(
            runtime.readiness,
            "ensure_ready",
            AsyncMock(side_effect=PersistenceStartupError("private diagnostic")),
        )
    else:
        monkeypatch.setattr(
            runtime.database,
            "read_session",
            Mock(side_effect=PersistenceBusyError("private diagnostic")),
        )

    response = client.get(_GRANTS, params={"group_id": registered_group}, headers=admin)

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert _GROUP_INSTANCE not in response.headers
    assert response.json() == {
        "detail": {"code": "skill_group_permissions_unavailable"}
    }


def test_group_id_can_be_the_exact_unicode_bom(
    client: TestClient, admin: dict[str, str]
) -> None:
    group_id = "\ufeff"
    registered = client.post(_GROUPS, json={"group_id": group_id}, headers=admin)
    assert registered.status_code == 204

    response = client.get(_GRANTS, params={"group_id": group_id}, headers=admin)

    assert response.status_code == 200
    assert response.json() == {"group_id": group_id, "items": []}


def test_verified_admin_can_grant_and_revoke_a_skill_idempotently(
    client: TestClient,
    admin: dict[str, str],
    registered_group: str,
    published_skill_source_id: UUID,
) -> None:
    group = {"group_id": registered_group}
    before = client.get(_GRANTS, params=group, headers=admin)
    token = before.headers[_GROUP_INSTANCE]
    assert before.json()["items"][0]["granted"] is False

    for operation, granted in (("grant", True), ("revoke", False)):
        command = _skill_command(operation, published_skill_source_id)
        for _ in range(2):
            response = client.patch(
                _GROUP_GRANTS,
                params=group,
                json=command,
                headers={**admin, _GROUP_INSTANCE: token},
            )
            assert response.status_code == 204
            assert response.content == b""
            assert response.headers["Cache-Control"] == "no-store"
            after = client.get(_GRANTS, params=group, headers=admin)
            assert after.status_code == 200
            assert after.headers[_GROUP_INSTANCE] == token
            assert after.json()["items"][0]["granted"] is granted


def test_recreated_group_does_not_inherit_grants_or_accept_stale_token(
    client: TestClient,
    admin: dict[str, str],
    registered_group: str,
    published_skill_source_id: UUID,
) -> None:
    group = {"group_id": registered_group}
    original = client.get(_GRANTS, params=group, headers=admin)
    stale_headers = {**admin, _GROUP_INSTANCE: original.headers[_GROUP_INSTANCE]}
    grant = _skill_command("grant", published_skill_source_id)
    revoke = _skill_command("revoke", published_skill_source_id)
    old_grant = client.patch(
        _GROUP_GRANTS, params=group, json=grant, headers=stale_headers
    )
    assert old_grant.status_code == 204
    blocked = client.request("DELETE", _GROUPS, json=group, headers=admin)
    assert blocked.status_code == 409
    revoked = client.patch(
        _GROUP_GRANTS, params=group, json=revoke, headers=stale_headers
    )
    assert revoked.status_code == 204
    deleted = client.request("DELETE", _GROUPS, json=group, headers=admin)
    assert deleted.status_code == 204
    assert client.post(_GROUPS, json=group, headers=admin).status_code == 204
    recreated = client.get(_GRANTS, params=group, headers=admin)
    current_token = recreated.headers[_GROUP_INSTANCE]
    assert current_token != stale_headers[_GROUP_INSTANCE]
    assert recreated.json()["items"][0]["granted"] is False

    rejected = client.patch(
        _GROUP_GRANTS, params=group, json=grant, headers=stale_headers
    )

    assert rejected.status_code == 409
    assert rejected.headers["Cache-Control"] == "no-store"
    assert rejected.json() == {"detail": {"code": "group_instance_changed"}}
    unchanged = client.get(_GRANTS, params=group, headers=admin)
    assert unchanged.json()["items"][0]["granted"] is False
    accepted = client.patch(
        _GROUP_GRANTS,
        params=group,
        json=grant,
        headers={**admin, _GROUP_INSTANCE: current_token},
    )
    assert accepted.status_code == 204
    updated = client.get(_GRANTS, params=group, headers=admin)
    assert updated.json()["items"][0]["granted"] is True


@pytest.mark.parametrize("role,status", [("", 401), ("member", 403)])
def test_unverified_or_non_admin_cannot_write_skill_grants(
    client: TestClient,
    admin: dict[str, str],
    signing_key: rsa.RSAPrivateKey,
    registered_group: str,
    role: str,
    status: int,
) -> None:
    group = {"group_id": registered_group}
    catalogue = client.get(_GRANTS, params=group, headers=admin)
    headers = _authorization(signing_key, role) if role else {}

    response = client.patch(
        _GROUP_GRANTS,
        params=group,
        json=_skill_command("revoke", uuid4()),
        headers={**headers, _GROUP_INSTANCE: catalogue.headers[_GROUP_INSTANCE]},
    )

    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    "instances",
    [
        pytest.param((), id="missing"),
        pytest.param(("A" * 32,), id="uppercase"),
        pytest.param(("private-value",), id="malformed"),
        pytest.param(("0" * 32, "0" * 32), id="duplicate"),
    ],
)
def test_missing_or_invalid_group_instance_returns_safe_validation_failure(
    client: TestClient,
    admin: dict[str, str],
    instances: tuple[str, ...],
) -> None:
    response = client.patch(
        _GROUP_GRANTS,
        params={"group_id": _GROUP_ID},
        json=_skill_command("revoke", uuid4()),
        headers=[*admin.items(), *((_GROUP_INSTANCE, token) for token in instances)],
    )

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    detail = response.json()["detail"]
    assert detail["code"] == "validation_error"
    (issue,) = detail["issues"]
    assert set(issue) == {"code", "path"}
    assert issue["path"].lower() == "header.group-instance"
    assert "private-value" not in response.text


@pytest.mark.parametrize(
    "override, expected_path",
    [
        pytest.param(
            {"operation": "replace"},
            "body.SkillGrantPatch.operation",
            id="unsupported-operation",
        ),
        pytest.param(
            {"action": "read"}, "body.SkillGrantPatch.action", id="unsupported-action"
        ),
        pytest.param(
            {"resource": {"kind": "connector", "connector_id": "connect"}},
            "body.SkillGrantPatch.resource.kind",
            id="unsupported-resource",
        ),
        pytest.param(
            {
                "resource": {
                    "kind": "skill",
                    "source_id": "private-value",
                    "name": "triage",
                }
            },
            "body.SkillGrantPatch.resource.source_id",
            id="invalid-source-id",
        ),
        pytest.param(
            {"resource": {"kind": "skill", "source_id": str(uuid4()), "name": 42}},
            "body.SkillGrantPatch.resource.name",
            id="non-string-name",
        ),
        pytest.param(
            {
                "resource": {
                    "kind": "skill",
                    "source_id": str(uuid4()),
                    "name": "triage",
                    "private-field": True,
                }
            },
            "body.SkillGrantPatch.resource",
            id="extra-resource-field",
        ),
        pytest.param(
            {"private-field": "private-value"},
            "body.SkillGrantPatch",
            id="extra-command-field",
        ),
    ],
)
def test_invalid_skill_grant_command_returns_safe_validation_failure(
    client: TestClient,
    admin: dict[str, str],
    override: dict[str, JsonValue],
    expected_path: str,
) -> None:
    command = {**_skill_command("revoke", uuid4()), **override}

    response = client.patch(
        _GROUP_GRANTS,
        params={"group_id": _GROUP_ID},
        json=command,
        headers={**admin, _GROUP_INSTANCE: "0" * 32},
    )

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    detail = response.json()["detail"]
    assert detail["code"] == "validation_error"
    assert expected_path in {issue["path"] for issue in detail["issues"]}
    assert all(set(issue) == {"code", "path"} for issue in detail["issues"])
    assert "private-field" not in response.text
    assert "private-value" not in response.text


def test_grant_rejects_pending_skill_as_not_published(
    client: TestClient,
    admin: dict[str, str],
    registered_group: str,
    published_skill_source_id: UUID,
) -> None:
    group = {"group_id": registered_group}
    catalogue = client.get(_GRANTS, params=group, headers=admin)

    response = client.patch(
        _GROUP_GRANTS,
        params=group,
        json=_skill_command("grant", published_skill_source_id, "pending-skill"),
        headers={**admin, _GROUP_INSTANCE: catalogue.headers[_GROUP_INSTANCE]},
    )

    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "skill_not_published"}}


def test_group_instance_header_is_documented_and_exposed_to_the_workspace(
    client: TestClient,
    admin: dict[str, str],
    registered_group: str,
) -> None:
    response = client.get("/api/admin/openapi.json", headers=admin)
    assert response.status_code == 200
    paths = response.json()["paths"]
    catalogue = paths["/permissions/skill-grants"]["get"]
    assert _GROUP_INSTANCE in catalogue["responses"]["200"]["headers"]
    patch = paths["/permissions/group-grants"]["patch"]
    (instance,) = (
        parameter for parameter in patch["parameters"] if parameter["in"] == "header"
    )
    assert instance["name"] == _GROUP_INSTANCE
    assert instance["required"] is True

    catalogue_response = client.get(
        _GRANTS,
        params={"group_id": registered_group},
        headers={**admin, "Origin": _WORKSPACE_ORIGIN},
    )
    assert catalogue_response.status_code == 200
    assert (
        catalogue_response.headers["Access-Control-Allow-Origin"] == _WORKSPACE_ORIGIN
    )
    exposed = catalogue_response.headers["Access-Control-Expose-Headers"].split(",")
    assert _GROUP_INSTANCE.lower() in {header.strip().lower() for header in exposed}
