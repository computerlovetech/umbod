from collections.abc import Iterator
from pathlib import Path
from unittest.mock import create_autospec
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.config import AdminAuthConfig, AppConfig
from umbod.core.skills.ports import SkillSourceConfigurationStore
from umbod.rest.main import create_app
from umbod.rest.skills.dependencies import get_skill_source_store

SOURCES = "/api/admin/skill-sources"
TYPES = "/api/admin/skill-source-types"
VALIDATE = f"{SOURCES}/validate"


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    return AppConfig(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
    )


@pytest.fixture
def client(settings: AppConfig) -> Iterator[TestClient]:
    with TestClient(create_app(settings, [])) as client:
        yield client


def _github_source(**config: object) -> dict[str, object]:
    return {
        "type": "github",
        "name": "Integration skills",
        "config": {
            "repository_url": "https://github.com/computerlovetech/umbod",
            "directory": "skills/integrations",
            "ref": "main",
            "access": {"type": "public"},
            **config,
        },
    }


def _create(client: TestClient) -> str:
    response = client.post(SOURCES, json=_github_source())
    assert response.status_code == 201
    return response.headers["Location"]


def test_discovery_only_advertises_github(client: TestClient) -> None:
    response = client.get(TYPES)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"items": [{"type": "github"}]}


def test_create_returns_and_persists_the_configured_source(client: TestClient) -> None:
    command = _github_source(
        access={"type": "github_app", "connection_id": "unresolved"}
    )
    created = client.post(SOURCES, json=command)

    assert created.status_code == 201
    source = created.json()
    source_id = UUID(source["id"])
    assert source == {**command, "id": str(source_id), "configuration_version": 1}
    location = created.headers["Location"]
    assert location == f"{SOURCES}/{source_id}"
    assert client.get(location).json() == source
    assert client.get(SOURCES).json() == {"items": [source]}


def test_validate_accepts_configuration_without_persisting_it(client: TestClient) -> None:
    command = _github_source(
        access={"type": "github_app", "connection_id": "unresolved"}
    )

    response = client.post(VALIDATE, json=command)

    assert response.status_code == 200
    assert response.json() is True
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get(SOURCES).json() == {"items": []}


@pytest.mark.parametrize(
    "field,value", [("ref", "private-value..main"), ("directory", "../private-value")]
)
def test_validate_rejects_invalid_configuration_without_echoing_input(
    client: TestClient, field: str, value: str
) -> None:
    response = client.post(VALIDATE, json=_github_source(**{field: value}))

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "validation_error"
    assert [issue["path"].split(".")[-1] for issue in detail["issues"]] == [field]
    assert "private-value" not in response.text


def test_replacement_does_not_allow_stale_writes(client: TestClient) -> None:
    location = _create(client)
    first = {**_github_source(ref="release"), "expected_configuration_version": 1}
    stale = {**_github_source(ref="other"), "expected_configuration_version": 1}
    committed = client.put(location, json=first)
    assert committed.status_code == 200
    assert committed.json()["configuration_version"] == 2

    response = client.put(location, json=stale)

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "skill_source_version_conflict",
        "current_configuration_version": 2,
    }
    assert client.get(location).json() == committed.json()


def test_equivalent_repository_url_does_not_change_the_configuration_version(
    client: TestClient,
) -> None:
    location = _create(client)
    source = _github_source(repository_url="HTTPS://GITHUB.COM/computerlovetech/umbod/")
    response = client.put(
        location, json={**source, "expected_configuration_version": 1}
    )

    assert response.status_code == 200
    assert response.json()["configuration_version"] == 1
    assert response.json()["config"] == _github_source()["config"]


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_missing_source_is_not_implicitly_created(
    client: TestClient, method: str
) -> None:
    data = (
        {"json": {**_github_source(), "expected_configuration_version": 1}}
        if method == "PUT"
        else {}
    )
    response = client.request(method, f"{SOURCES}/{uuid4()}", **data)

    assert response.status_code == 404
    assert response.json()["detail"] == {"code": "skill_source_not_found"}
    assert client.get(SOURCES).json() == {"items": []}


@pytest.mark.parametrize(
    "command",
    [
        {**_github_source(), "type": "unrecognized"},
        _github_source(
            repository_url="https://github.com@outside.invalid/team/private-value"
        ),
        _github_source(
            repository_url="https://github.com/computerlovetech/private-value.git"
        ),
        _github_source(directory="../private-value"),
        _github_source(access={"type": "unknown"}),
        _github_source(access={"type": "public", "private-key": "private-value"}),
        _github_source(
            access={
                "type": "github_app",
                "connection_id": "app",
                "private-key": "private-value",
            }
        ),
        {**_github_source(), "skills": [{"content": "private-value"}]},
    ],
)
def test_invalid_config_is_rejected_without_echoing_input(
    client: TestClient, command: dict[str, object]
) -> None:
    response = client.post(SOURCES, json=command)

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "validation_error"
    assert "private-value" not in response.text
    assert "private-key" not in response.text
    assert client.get(SOURCES).json() == {"items": []}


@pytest.mark.parametrize("version", [True, "1", 1.0, 0])
def test_replacement_requires_a_positive_integer_version(
    client: TestClient, version: object
) -> None:
    location = _create(client)
    response = client.put(
        location, json={**_github_source(), "expected_configuration_version": version}
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "authentication,status",
    [
        (AdminAuthConfig(mode="jwt"), 401),
        (AdminAuthConfig(mode="simulation", simulated_admin=False), 403),
        (AdminAuthConfig(mode="disabled"), 401),
    ],
)
def test_source_management_requires_an_administrator(
    settings: AppConfig, authentication: AdminAuthConfig, status: int
) -> None:
    denied_settings = settings.model_copy(
        update={"admin_authentication": authentication}
    )
    with TestClient(create_app(denied_settings, [])) as client:
        assert client.get(TYPES).status_code == status
        assert client.get(SOURCES).status_code == status
        assert client.post(SOURCES, json=_github_source()).status_code == status
        assert client.post(VALIDATE, json=_github_source()).status_code == status


def test_cookie_csrf_prevents_creating_a_source(client: TestClient) -> None:
    response = client.post(
        SOURCES, json=_github_source(), headers={"Cookie": "gateway=yes"}
    )

    assert response.status_code == 403
    assert client.get(SOURCES).json() == {"items": []}


def test_github_backed_sources_do_not_expose_a_skill_write_route(
    client: TestClient,
) -> None:
    location = _create(client)
    response = client.put(
        f"{location}/skills/integration", json={"content": "replacement"}
    )

    assert response.status_code == 404


def test_failed_replacement_is_sanitized_and_preserves_the_saved_source(
    client: TestClient,
) -> None:
    location = _create(client)
    original = client.get(location).json()
    root = client.app
    assert isinstance(root, FastAPI)
    admin = next(
        route.app
        for route in root.routes
        if isinstance(route, Mount) and route.path == "/api/admin"
    )
    assert isinstance(admin, FastAPI)
    store = create_autospec(SkillSourceConfigurationStore, instance=True)
    store.replace.side_effect = RuntimeError("private storage diagnostic")

    def failed_store() -> SkillSourceConfigurationStore:
        return store

    admin.dependency_overrides[get_skill_source_store] = failed_store
    try:
        response = client.put(
            location,
            json={**_github_source(ref="release"), "expected_configuration_version": 1},
        )
    finally:
        del admin.dependency_overrides[get_skill_source_store]

    assert response.status_code == 500
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "internal_server_error"}}
    assert client.get(location).json() == original


def test_openapi_documents_source_headers_and_errors(client: TestClient) -> None:
    response = client.get("/api/admin/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    post = paths["/skill-sources"]["post"]["responses"]
    put = paths["/skill-sources/{source_id}"]["put"]["responses"]

    assert "Location" in post["201"]["headers"]
    assert post["422"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/ValidationFailureResponse"
    )
    assert put["409"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/ConflictResponse"
    )
