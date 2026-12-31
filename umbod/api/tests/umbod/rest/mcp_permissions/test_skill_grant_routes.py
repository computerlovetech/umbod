import json
import re
from collections.abc import Iterator
from time import time
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.connector_grant_http import group_instance_id
from tests.support.skill_grant_persistence import preview_skills, publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    preview_skill_snapshot,
)
from tests.umbod.rest.groups.deletion_review_http import GroupDeletionHttp
from umbod.config import AppConfig
from umbod.core.callers import AuthenticationProvenance
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database, PersistenceBusyError, PersistenceRuntime
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillRef
from umbod.core.skills.sources import PublishedSkillSnapshot
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.authentication.caller import caller_context_from_claims
from umbod.rest.authentication.deps import (
    ADMIN_AUTHORIZED_STATE_KEY,
    CALLER_CONTEXT_STATE_KEY,
    VERIFIED_ACCESS_CLAIMS_STATE_KEY,
)
from umbod.rest.authentication.verifiers import ProductionJwksJwtVerifier
from umbod.rest.dependencies import DEPENDENCY_FACTORIES_STATE_KEY
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.mcp_permissions.target_grant_routes import router
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories


_GROUPS = "/api/admin/groups"
_ISSUER = "https://identity.example/"
_AUDIENCE = "umbod-api"
_WORKSPACE_ORIGIN = "https://workspace.example"
_GROUP_ID = " Team/Operations +% "


def _path(instance: str) -> str:
    return f"/api/admin/permissions/targets/group/{instance}/skill-grants"


def test_simulated_admin_can_read_but_cannot_write_skill_grants(
    runtime: PersistenceRuntime
) -> None:
    settings = AppConfig(
        runtime={"profile": "local", "auth": "dev"},
        rest={"metrics_enabled": False},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
    )
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
    app = create_app_with_dependency_factories(factories)
    group = {"group_id": _GROUP_ID}
    with TestClient(app) as client:
        assert client.post(_GROUPS, json=group).status_code == 204
        path = _path(group_instance_id(client, _GROUP_ID))
        catalogue = client.get(path)
        assert catalogue.status_code == 200
        assert catalogue.json()["can_edit"] is False
        response = client.patch(path, json=_skill_command("revoke", uuid4()))

    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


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
) -> Iterator[TestClient]:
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
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
    app = create_app_with_dependency_factories(factories, admin_verifier=verifier)
    with TestClient(app) as transport:
        yield transport


@pytest.fixture
def admin(signing_key: rsa.RSAPrivateKey) -> dict[str, str]:
    return _authorization(signing_key, "umbod-admins")


@pytest.fixture
def registered_instance(client: TestClient, admin: dict[str, str]) -> str:
    response = client.post(_GROUPS, json={"group_id": _GROUP_ID}, headers=admin)
    assert response.status_code == 204
    return group_instance_id(client, _GROUP_ID, headers=admin)


async def _seed_publication(database: Database) -> UUID:
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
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


def test_verified_admin_can_stage_and_enable_target_skills_with_group_sources(
    client: TestClient, admin: dict[str, str], registered_instance: str, published_skill_source_id: UUID,
) -> None:
    grant = client.patch(
        _path(registered_instance), headers=admin, json=_skill_command("grant", published_skill_source_id),
    )
    assert grant.status_code == 204
    membership = {"group_id": _GROUP_ID, "instance_id": registered_instance}
    agent = client.post("/api/admin/tokens/agents", headers=admin, json={
        "display_name": "Worker", "memberships": [membership], "expires_at": None,
    })
    agent_id = agent.json()["metadata"]["agent_id"]
    path = f"/api/admin/permissions/targets/agent/{agent_id}/skill-grants"
    ref = {"source_id": str(published_skill_source_id), "name": "triage"}

    initial = client.get(path, headers=admin)

    assert initial.status_code == 200
    assert initial.headers["Cache-Control"] == "no-store"
    etag = initial.json()["etag"]
    assert re.fullmatch(r"[a-f0-9]{64}", etag)
    assert initial.json() == {
        "target": {"kind": "agent", "target_id": agent_id},
        "etag": etag, "enabled": False, "requires_opt_in": True, "can_edit": True,
        "items": [{**ref, "source_label": "Team skills", "description": "Triage new issues."}],
        "direct": [], "inherited": [{**membership, "skills": [ref]}], "effective": [],
    }
    request = {"expected_etag": etag, "enabled": False, "direct": [ref]}
    staged = client.put(path, headers=admin, json=request)
    assert staged.status_code == 200
    staged_etag = staged.json()["etag"]
    assert staged_etag != etag
    assert staged.json() == {**initial.json(), "direct": [ref], "etag": staged_etag}
    conflict = client.put(path, headers=admin, json={**request, "enabled": True})
    assert conflict.status_code == 409
    assert conflict.headers["Cache-Control"] == "no-store"
    assert client.get(path, headers=admin).json() == staged.json()

    enabled = client.put(path, headers=admin, json={
        "expected_etag": staged_etag, "enabled": True, "direct": [],
    })
    assert enabled.status_code == 200
    assert enabled.headers["Cache-Control"] == "no-store"
    assert enabled.json() == {
        **initial.json(), "enabled": True, "effective": [ref], "etag": enabled.json()["etag"],
    }
    assert client.get(path, headers=admin).json() == enabled.json()


def test_skill_replacement_rejects_malformed_and_unpublished_assignments_without_disclosure(
    client: TestClient, admin: dict[str, str],
) -> None:
    agent = client.post("/api/admin/tokens/agents", headers=admin, json={
        "display_name": "Worker", "memberships": [], "expires_at": None,
    })
    agent_id = agent.json()["metadata"]["agent_id"]
    path = f"/api/admin/permissions/targets/agent/{agent_id}/skill-grants"
    before = client.get(path, headers=admin).json()
    request = {"expected_etag": before["etag"], "enabled": True, "direct": []}
    ref = {"source_id": str(uuid4()), "name": "private-skill"}
    for change in ({"can_edit": True}, {"direct": [ref]}):
        failure = client.put(path, headers=admin, json={**request, **change})
        assert failure.status_code == 422
        assert failure.json() == {"detail": "Invalid permission grant"}
        assert failure.headers["Cache-Control"] == "no-store"
    assert client.get(path, headers=admin).json() == before


async def _seed_catalogue(database: Database) -> tuple[str, str]:
    group = await register_skill_group(database, _GROUP_ID)
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, source, "approved", "review", "triage")
    await preview_skills(snapshots, source, "pending", "pending-skill")
    grants = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    assert await grants.grant(group, SkillRef(source_id=source.id, name="triage")) is True
    return group.instance_id, str(source.id)


def test_catalogue_reads_exact_instance_and_only_published_skill_metadata_together(
    grant_routes: TestClient, runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert grant_routes.portal is not None
    instance, source_id = grant_routes.portal.call(_seed_catalogue, runtime.database)
    sessions = Mock(wraps=runtime.database.read_session)
    monkeypatch.setattr(runtime.database, "read_session", sessions)

    response = grant_routes.get(_path(instance))

    sessions.assert_called_once()
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    metadata = {"source_id": source_id, "source_label": "Team skills", "description": "Work instructions"}
    assert response.json() == {
        "target": {"kind": "group", "target_id": instance}, "group_id": _GROUP_ID, "can_edit": True,
        "items": [
            {**metadata, "name": "review", "granted": False},
            {**metadata, "name": "triage", "granted": True},
        ],
    }


@pytest.mark.parametrize("role,status", [("", 401), ("member", 403)])
def test_unverified_or_non_admin_cannot_read_or_change_skill_grants(
    client: TestClient, signing_key: rsa.RSAPrivateKey, registered_instance: str, role: str, status: int,
    published_skill_source_id: UUID, admin: dict[str, str],
) -> None:
    headers = _authorization(signing_key, role) if role else {}
    path = _path(registered_instance)
    before = client.get(path, headers=admin).raise_for_status().json()
    for response in (
        client.get(path, headers=headers),
        client.patch(path, headers=headers, json=_skill_command("grant", published_skill_source_id)),
    ):
        assert response.status_code == status
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {"detail": "Unauthorized" if status == 401 else "Forbidden"}
    assert client.get(path, headers=admin).json() == before


def test_registered_group_without_publications_returns_empty_catalogue(
    client: TestClient, admin: dict[str, str], registered_instance: str,
) -> None:
    response = client.get(_path(registered_instance), headers={**admin, "Origin": _WORKSPACE_ORIGIN})
    assert response.status_code == 200
    assert response.json() == {
        "target": {"kind": "group", "target_id": registered_instance}, "group_id": _GROUP_ID,
        "can_edit": True, "items": [],
    }
    assert response.headers["Access-Control-Allow-Origin"] == _WORKSPACE_ORIGIN
    assert "group-instance" not in response.headers.get("Access-Control-Expose-Headers", "").lower()


@pytest.fixture
def grant_routes(runtime: PersistenceRuntime) -> Iterator[TestClient]:
    app = FastAPI()
    config = AppConfig()
    app.dependency_overrides[get_app_config] = lambda: config
    app.include_router(router, prefix="/api/admin/permissions")
    claims = JwtClaims(claims={"iss": _ISSUER, "sub": "admin", "groups": ["umbod-admins"]})
    with TestClient(app) as client:
        client.app_state[DEPENDENCY_FACTORIES_STATE_KEY] = ConnectorApiDependencyFactories.from_settings(
            config, runtime,
        )
        client.app_state[ADMIN_AUTHORIZED_STATE_KEY] = True
        client.app_state[VERIFIED_ACCESS_CLAIMS_STATE_KEY] = claims
        client.app_state[CALLER_CONTEXT_STATE_KEY] = caller_context_from_claims(
            claims, AuthenticationProvenance.UPSTREAM_VERIFIED,
        )
        yield client


@pytest.mark.parametrize("missing", [ADMIN_AUTHORIZED_STATE_KEY, VERIFIED_ACCESS_CLAIMS_STATE_KEY])
def test_catalogue_requires_admin_and_claims_before_reading(
    grant_routes: TestClient, missing: str, runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions = Mock(wraps=runtime.database.read_session)
    monkeypatch.setattr(runtime.database, "read_session", sessions)
    del grant_routes.app_state[missing]
    denied = grant_routes.get(_path(uuid4().hex))
    assert denied.status_code == 401
    assert denied.json() == {"detail": "Unauthorized"}
    assert denied.headers["Cache-Control"] == "no-store"
    sessions.assert_not_called()


def test_catalogue_sanitizes_unexpected_storage_errors(
    grant_routes: TestClient, runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime.database, "read_session", Mock(side_effect=RuntimeError("private")))

    response = grant_routes.get(_path(uuid4().hex))

    assert response.status_code == 500
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": "Grant request failed"}


@pytest.mark.parametrize("failure", ["read", "readiness"])
def test_storage_failure_is_reported_without_internal_details(
    client: TestClient,
    admin: dict[str, str],
    runtime: PersistenceRuntime,
    registered_instance: str,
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

    response = client.get(_path(registered_instance), headers=admin)
    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": "Grant storage unavailable"}
    write = client.patch(_path(registered_instance), headers=admin, json=_skill_command("revoke", uuid4()))
    assert write.status_code == 503
    assert write.headers["Cache-Control"] == "no-store"
    assert write.json() == {"detail": {"code": "storage_unavailable"}}


def test_group_id_can_be_the_exact_unicode_bom(
    client: TestClient, admin: dict[str, str]
) -> None:
    group_id = "\ufeff"
    registered = client.post(_GROUPS, json={"group_id": group_id}, headers=admin)
    assert registered.status_code == 204
    instance = group_instance_id(client, group_id, headers=admin)
    response = client.get(_path(instance), headers=admin)
    assert response.status_code == 200
    assert response.json() == {
        "target": {"kind": "group", "target_id": instance}, "group_id": group_id, "can_edit": True, "items": [],
    }


def test_verified_admin_can_grant_and_revoke_a_skill_idempotently(
    client: TestClient, admin: dict[str, str], registered_instance: str, published_skill_source_id: UUID,
) -> None:
    path = _path(registered_instance)
    before = client.get(path, headers=admin).json()
    item, = before["items"]
    assert item["granted"] is False
    for operation, granted in (("grant", True), ("revoke", False)):
        command = _skill_command(operation, published_skill_source_id)
        for _ in range(2):
            response = client.patch(path, json=command, headers=admin)
            assert response.status_code == 204
            assert response.content == b""
            assert response.headers["Cache-Control"] == "no-store"
            after = client.get(path, headers=admin)
            assert after.status_code == 200
            assert after.json() == {**before, "items": [{**item, "granted": granted}]}


def test_recreated_group_does_not_inherit_grants_or_accept_stale_instance(
    client: TestClient, admin: dict[str, str], registered_instance: str, published_skill_source_id: UUID,
) -> None:
    path = _path(registered_instance)
    grant = _skill_command("grant", published_skill_source_id)
    revoke = _skill_command("revoke", published_skill_source_id)
    assert client.patch(path, json=grant, headers=admin).status_code == 204
    review = GroupDeletionHttp(client, _GROUP_ID, admin)
    assert review.prepare().status_code == 409
    assert client.patch(path, json=revoke, headers=admin).status_code == 204
    review.complete()
    assert client.post(_GROUPS, json={"group_id": _GROUP_ID}, headers=admin).status_code == 204
    current = _path(group_instance_id(client, _GROUP_ID, headers=admin))
    assert current != path
    recreated = client.get(current, headers=admin)
    assert recreated.json()["items"][0]["granted"] is False

    rejected = client.patch(path, json=grant, headers=admin)

    assert rejected.status_code == 409
    assert rejected.headers["Cache-Control"] == "no-store"
    assert rejected.json() == {"detail": {"code": "group_instance_changed"}}
    assert client.get(current, headers=admin).json() == recreated.json()
    assert client.patch(current, json=grant, headers=admin).status_code == 204
    assert client.get(current, headers=admin).json()["items"][0]["granted"] is True


def test_invalid_skill_paths_and_commands_are_redacted_before_mutation(
    client: TestClient, admin: dict[str, str], registered_instance: str, published_skill_source_id: UUID,
) -> None:
    path = _path(registered_instance)
    before = client.get(path, headers=admin).raise_for_status().json()
    command = _skill_command("grant", published_skill_source_id)
    resource = command["resource"]
    assert isinstance(resource, dict)
    overrides = (
        {"operation": "replace"}, {"action": "read"},
        {"resource": {"kind": "connector", "connector_id": "connect"}},
        {"resource": {**resource, "source_id": "private-value"}},
        {"resource": {**resource, "name": 42}},
        {"resource": {**resource, "private-field": True}}, {"private-field": "private-value"},
    )
    for url, body in (
        (_path("A" * 32), command), (_path("private-value"), command),
        *((path, {**command, **override}) for override in overrides),
    ):
        response = client.patch(url, json=body, headers=admin)
        assert response.status_code == 422
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {"detail": "Invalid permission grant"}
    assert client.get(path, headers=admin).json() == before


def test_superseded_publication_cannot_be_granted_from_an_old_catalogue(
    grant_routes: TestClient, runtime: PersistenceRuntime,
) -> None:
    assert grant_routes.portal is not None
    call = grant_routes.portal.call
    group = call(register_skill_group, runtime.database, _GROUP_ID)
    source = call(configure_skill_source, runtime.database)
    store = DatabaseSkillSnapshotStore(runtime.database, registry=DEFAULT_TARGET_REGISTRY)
    call(publish_skills, store, source, "approved", "review", "triage")
    path = _path(group.instance_id)
    previous = grant_routes.get(path).raise_for_status().json()
    assert [item["name"] for item in previous["items"]] == ["review", "triage"]
    call(publish_skills, store, source, "new", "review")
    rejected = grant_routes.patch(path, json=_skill_command("grant", source.id))
    assert rejected.status_code == 404
    assert rejected.json() == {"detail": {"code": "skill_not_published"}}
    assert grant_routes.get(path).json() == {**previous, "items": previous["items"][:1]}


def test_grant_rejects_pending_skill_as_not_published(
    client: TestClient, admin: dict[str, str], registered_instance: str, published_skill_source_id: UUID,
) -> None:
    path = _path(registered_instance)
    before = client.get(path, headers=admin).raise_for_status().json()
    response = client.patch(
        path, headers=admin, json=_skill_command("grant", published_skill_source_id, "pending-skill"),
    )
    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "skill_not_published"}}
    assert client.get(path, headers=admin).json() == before
