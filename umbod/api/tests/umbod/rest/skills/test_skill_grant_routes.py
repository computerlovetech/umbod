import json
from collections.abc import Iterator
from pathlib import Path
from time import time
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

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
_ISSUER = "https://identity.example/"
_AUDIENCE = "umbod-api"
_GROUP_ID = " Team/Operations +% "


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
    response = client.post(
        "/api/admin/groups", json={"group_id": _GROUP_ID}, headers=admin
    )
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


def test_verified_admin_with_exact_group_id_receives_only_published_skill_metadata(
    client: TestClient,
    admin: dict[str, str],
    runtime: PersistenceRuntime,
    registered_group: str,
) -> None:
    assert client.portal is not None
    source_id = client.portal.call(_seed_publication, runtime.database)

    response = client.get(_GRANTS, params={"group_id": registered_group}, headers=admin)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "group_id": registered_group,
        "items": [
            {
                "source_id": str(source_id),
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


def test_registered_group_without_publications_returns_empty_catalogue(
    client: TestClient,
    admin: dict[str, str],
    registered_group: str,
) -> None:
    response = client.get(_GRANTS, params={"group_id": registered_group}, headers=admin)

    assert response.status_code == 200
    assert response.json() == {"group_id": registered_group, "items": []}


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
    assert response.json() == {
        "detail": {"code": "skill_group_permissions_unavailable"}
    }


def test_group_id_can_be_the_exact_unicode_bom(
    client: TestClient, admin: dict[str, str]
) -> None:
    group_id = "\ufeff"
    registered = client.post(
        "/api/admin/groups", json={"group_id": group_id}, headers=admin
    )
    assert registered.status_code == 204

    response = client.get(_GRANTS, params={"group_id": group_id}, headers=admin)

    assert response.status_code == 200
    assert response.json() == {"group_id": group_id, "items": []}
