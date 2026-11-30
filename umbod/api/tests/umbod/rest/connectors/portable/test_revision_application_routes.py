from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.portable_revision_application import RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from tests.umbod.rest.connectors.portable.test_portable_connector_routes import _headers
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.connectors.portable.contracts import PortableHttpAccess, PreparedPortableConnector
from umbod.core.connectors.portable.managed.revision_application import ApplyPortableRevision
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.connectors.portable.runtime import AdminPortableRuntime, BoundedDraftValidator
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_SETTINGS = "/api/admin/system-settings/portable-connectors"


@pytest.fixture
def admin_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, ApplyPortableRevision]]:
    deployment = tmp_path / "availability.json"
    deployment.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    settings = APISettings(
        rest={"metrics_enabled": False},
        admin_authentication={"mode": "jwt", "environment": "development", "jwt_header_name": "Authorization"},
        endpoints={"site_base_url": "https://site.example.com"},
    )
    persistence = create_inmemory_runtime()
    runtime = RevisionTestRuntime()
    validator = BoundedDraftValidator(runtime)

    async def open_validator(self: AdminPortableRuntime) -> BoundedDraftValidator:
        return validator

    async def prepare(self: AdminPortableRuntime, source: str) -> PreparedPortableConnector:
        return await runtime.prepare(source)

    async def check_configuration(
        self: AdminPortableRuntime, connector: PreparedPortableConnector, configuration: dict[str, JsonValue],
        access: PortableHttpAccess,
    ) -> bool:
        return await runtime.check_configuration(connector, configuration, access)

    monkeypatch.setattr(AdminPortableRuntime, "draft_validator", open_validator)
    monkeypatch.setattr(AdminPortableRuntime, "prepare", prepare)
    monkeypatch.setattr(AdminPortableRuntime, "check_configuration", check_configuration)
    factories = ConnectorApiDependencyFactories.from_settings(settings, persistence, [])
    with TestClient(create_app_with_dependency_factories(factories)) as client:
        assert client.portal is not None
        _, _, command = client.portal.call(prepare_apply_scenario, RevisionApplyScenario(persistence.database, runtime))
        yield client, command


def _admin_app(client: TestClient) -> FastAPI:
    return next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/admin")


def _verified_subject() -> CallerContext:
    return CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://example.test"), subject="second"),
    )


def _revision_endpoint(command: ApplyPortableRevision) -> str:
    return f"/api/admin/connectors/portable/{command.connector_id}/revision"


def _endpoint(command: ApplyPortableRevision) -> str:
    return f"{_revision_endpoint(command)}/apply"


def _body(command: ApplyPortableRevision) -> dict[str, str]:
    return {
        "candidate_revision_id": str(command.candidate_revision_id),
        "expected_active_revision_id": str(command.expected_active_revision_id),
    }


def test_apply_requires_authorized_admin_and_verified_subject(admin_client: tuple[TestClient, ApplyPortableRevision]) -> None:
    client, command = admin_client
    endpoint = _endpoint(command)
    assert client.post(endpoint, json=_body(command)).status_code == 401
    assert client.post(endpoint, json=_body(command), headers=_headers("umbod-admins")).status_code == 401

    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    assert client.post(endpoint, json=_body(command), headers=_headers("other")).status_code == 403


def test_active_revision_requires_authorized_admin_and_verified_subject(
    admin_client: tuple[TestClient, ApplyPortableRevision],
) -> None:
    client, command = admin_client
    endpoint = _revision_endpoint(command)
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers=_headers("umbod-admins")).status_code == 401

    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    assert client.get(endpoint, headers=_headers("other")).status_code == 403
    response = client.get(endpoint, headers=_headers("umbod-admins"))
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"active_revision_id": str(command.expected_active_revision_id)}
    missing = client.get(_revision_endpoint(command).replace(str(command.connector_id), str(uuid4())), headers=_headers("umbod-admins"))
    assert missing.status_code == 404
    assert missing.json() == {"detail": {"code": "portable_connector_not_found"}}


def test_apply_requires_authoring_enabled(admin_client: tuple[TestClient, ApplyPortableRevision]) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject

    denied = client.post(_endpoint(command), json=_body(command), headers=_headers("umbod-admins"))

    assert denied.status_code == 409
    assert denied.json() == {"detail": {"code": "portable_drafts_disabled"}}


@pytest.mark.parametrize("body", [
    {"candidate_revision_id": "not-a-uuid", "expected_active_revision_id": "not-a-uuid"},
    {"candidate_revision_id": str(uuid4()), "expected_active_revision_id": str(uuid4()), "source": "not returned"},
    [],
])
def test_apply_rejects_malformed_body(
    admin_client: tuple[TestClient, ApplyPortableRevision], body: object,
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = _headers("umbod-admins")
    assert client.patch(_SETTINGS, headers=headers, json={"enabled": True}).status_code == 200

    denied = client.post(_endpoint(command), json=body, headers=headers)

    assert denied.status_code == 422
    assert denied.json() == {"detail": {"code": "invalid_portable_request"}}


def test_apply_success_and_stale_retry_use_sanitized_contract(admin_client: tuple[TestClient, ApplyPortableRevision]) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = _headers("umbod-admins")
    assert client.patch(_SETTINGS, headers=headers, json={"enabled": True}).status_code == 200
    missing = client.post(_endpoint(command), json={**_body(command), "candidate_revision_id": str(uuid4())}, headers=headers)
    assert missing.status_code == 404
    assert missing.json() == {"detail": {"code": "portable_candidate_not_found"}}

    applied = client.post(_endpoint(command), json=_body(command), headers=headers)

    assert applied.status_code == 200
    assert applied.json() == {
        "connector_id": str(command.connector_id),
        "previous_active_revision_id": str(command.expected_active_revision_id),
        "active_revision_id": str(command.candidate_revision_id),
    }
    assert client.patch(_SETTINGS, headers=headers, json={"enabled": False}).status_code == 200
    current = client.get(_revision_endpoint(command), headers=headers)
    assert current.status_code == 200
    assert current.json() == {"active_revision_id": str(command.candidate_revision_id)}
    assert client.patch(_SETTINGS, headers=headers, json={"enabled": True}).status_code == 200
    retry = client.post(_endpoint(command), json=_body(command), headers=headers)
    assert retry.status_code == 409
    assert retry.json() == {"detail": {"code": "portable_active_revision_changed"}}
    assert client.delete(f"/api/admin/connectors/portable/{command.connector_id}/publication", headers=headers).status_code == 200
    unpublished = client.get(_revision_endpoint(command), headers=headers)
    assert unpublished.status_code == 200
    assert unpublished.json() == {"active_revision_id": str(command.candidate_revision_id)}
