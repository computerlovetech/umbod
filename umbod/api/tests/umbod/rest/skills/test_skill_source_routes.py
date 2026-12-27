from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from unittest.mock import create_autospec
from uuid import UUID, uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.admin_applications import admin_application
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from tests.umbod.rest.groups.deletion_review_http import REVIEWS
from umbod.config import AdminAuthConfig, AppConfig
from umbod.config.defaults import PUBLIC_SITE_ORIGIN
from umbod.core.administrator.skills.ownership import setup_owner
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.skills.configuration import (
    ConfiguredSkillSource,
    GitHubSourceConfig,
    GitHubSourceDefinition,
    SkillSourceConfigurationFailure,
)
from umbod.core.skills.ports import (
    SkillSourceAccessChecker,
    SkillSourceConfigurationStore,
)
from umbod.core.skills.setup import CreateSource, Pending
from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.skills import router as skill_sources_router
from umbod.rest.skills.dependencies import (
    get_skill_source_access_checker,
    get_skill_source_store,
    get_skill_source_setup,
)

SOURCES = "/api/admin/skill-sources"
WEB = {"Origin": PUBLIC_SITE_ORIGIN, "X-Umbod-Web-Request": "1"}
DELETE_SOURCE = {"operation": "delete_skill_source", "expected_configuration_version": 1}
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


class InMemoryAccessChecker:
    def __init__(self) -> None:
        self.outcome: Literal[True] | SkillSourceReadFailure = True
        self.checked: list[GitHubSourceConfig] = []

    async def verify_access(
        self, config: GitHubSourceConfig
    ) -> Literal[True] | SkillSourceReadFailure:
        self.checked.append(config)
        return self.outcome


def _admin_app(root: FastAPI) -> FastAPI:
    admin = next(
        route.app
        for route in root.routes
        if isinstance(route, Mount) and route.path == "/api/admin"
    )
    assert isinstance(admin, FastAPI)
    return admin


@pytest.fixture
def checker() -> InMemoryAccessChecker:
    return InMemoryAccessChecker()


@pytest.fixture
def client(settings: AppConfig, checker: InMemoryAccessChecker) -> Iterator[TestClient]:
    with _checked_client(create_app(settings, []), checker) as mounted:
        yield mounted


@pytest.fixture(scope="module")
def skill_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(skill_sources_router, reuse_routes=reuse_admin_routes)


@pytest.fixture
def validation_client(
    settings: AppConfig, checker: InMemoryAccessChecker, skill_routes: FastApiTestApplicationFactory,
) -> Iterator[TestClient]:
    with _checked_client(admin_application(skill_routes.create(), settings), checker) as focused:
        yield focused


@contextmanager
def _checked_client(root: FastAPI, checker: InMemoryAccessChecker) -> Iterator[TestClient]:
    def access_checker() -> SkillSourceAccessChecker:
        return checker

    _admin_app(root).dependency_overrides[get_skill_source_access_checker] = (
        access_checker
    )
    with TestClient(root) as client:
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


def test_verified_admin_can_review_another_admins_proposal_and_save_final_configuration_once(
    settings: AppConfig, checker: InMemoryAccessChecker,
) -> None:
    runtime = create_inmemory_runtime()
    root = create_app_with_dependency_factories(ConnectorApiDependencyFactories.from_settings(settings, runtime, ()))
    admin = _admin_app(root)
    issuer = "https://issuer.example"

    def caller() -> CallerContext:
        return CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value=issuer), subject="owner"),
        )

    owner = setup_owner(caller())
    assert owner is not False
    source = GitHubSourceDefinition.model_validate(_github_source())
    with _checked_client(root, checker) as client:
        assert client.portal is not None
        setup = get_skill_source_setup(runtime.database)
        pending = client.portal.call(setup.prepare, owner, uuid4(), CreateSource(action="create", source=source))
        assert isinstance(pending, Pending)
        path = f"/api/admin/skill-source-setups/{pending.setup_id}"
        hidden = client.get(path)
        assert hidden.status_code == 404
        assert source.name not in hidden.text
        admin.dependency_overrides[get_caller_context] = caller
        issuer = "https://other.example"
        review = client.get(path)
        assert review.json()["proposal"]["source"] == _github_source()
        assert review.headers["cache-control"] == "no-store"
        assert review.headers["referrer-policy"] == "no-referrer"
        assert client.post(f"{path}/cancel", json={}, headers={"Origin": "https://other.example"}).status_code == 404
        client.headers.update({"Origin": settings.endpoints.site_base_url, "X-Umbod-Web-Request": "1"})
        approval = f"{path}/approve"
        invalid = client.post(approval, json={"source": _github_source(private_key="sensitive-probe")})
        assert invalid.status_code == 422
        assert "sensitive-probe" not in invalid.text
        assert checker.checked == []
        final = _github_source(ref="reviewed")
        checker.outcome = SkillSourceReadFailure.SOURCE_UNAVAILABLE
        assert client.post(approval, json={"source": final}).status_code == 422
        assert client.get(SOURCES).json() == {"items": []}
        checker.outcome = True
        receipt = client.post(approval, json={"source": final}).json()
        assert receipt["status"] == "saved"
        assert client.get(path).json() == receipt
        replay = client.post(approval, json={"source": _github_source()})
        assert replay.status_code == 409
        assert replay.json()["detail"]["code"] == "already_saved"
        assert len(checker.checked) == 2
        assert client.get(SOURCES).json()["items"] == [
            {**final, "id": receipt["source_id"], "configuration_version": 1}
        ]


def test_source_pages_reuse_the_public_list_without_access_checks(client: TestClient, checker: InMemoryAccessChecker) -> None:
    _create(client)
    _create(client)
    checker.checked.clear()
    complete = client.get(SOURCES).json()
    assert set(complete) == {"items"}
    first = client.get(SOURCES, params={"page_size": 1})
    assert first.headers["Cache-Control"] == "no-store"
    assert first.json()["items"] == complete["items"][:1]
    params = {"page_size": 1, "cursor": first.json()["page"]["next_cursor"]}
    last = client.get(SOURCES, params=params)
    assert last.json() == {"items": complete["items"][1:], "page": {"next_cursor": None, "has_more": False}}
    invalid = client.get(SOURCES, params={**params, "cursor": "bad"})
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["issues"] == [{"path": "query.cursor", "code": "invalid_cursor"}]
    assert checker.checked == []


def test_source_continuation_preserves_storage_failure(client: TestClient) -> None:
    _create(client)
    _create(client)
    first = client.get(SOURCES, params={"page_size": 1}).json()
    store = create_autospec(SkillSourceConfigurationStore, instance=True)
    store.list_sources.return_value = SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE

    def unavailable() -> SkillSourceConfigurationStore:
        return store

    assert isinstance(client.app, FastAPI)
    _admin_app(client.app).dependency_overrides[get_skill_source_store] = unavailable
    response = client.get(SOURCES, params={"page_size": 1, "cursor": first["page"]["next_cursor"]})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE}}
    store.list_sources.assert_awaited_once_with()


def test_skill_source_persists_its_github_app_connection_reference(client: TestClient) -> None:
    access = {"type": "github_app", "connection_id": "team-skills"}
    created = client.post(SOURCES, json=_github_source(access=access))

    assert created.status_code == 201
    source = client.get(created.headers["Location"])
    assert source.status_code == 200
    assert source.json()["config"]["access"] == access


def test_discovery_describes_github_without_storage_or_repository_access(
    client: TestClient, checker: InMemoryAccessChecker,
) -> None:
    def unexpected_store() -> SkillSourceConfigurationStore:
        pytest.fail("Discovery must not resolve the source store")

    root = client.app
    assert isinstance(root, FastAPI)
    _admin_app(root).dependency_overrides[get_skill_source_store] = unexpected_store

    response = client.get(TYPES)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert checker.checked == []
    public = {
        "type": "object",
        "additionalProperties": False,
        "required": ["type"],
        "properties": {"type": {"type": "string", "const": "public"}},
    }
    app = {
        "type": "object",
        "additionalProperties": False,
        "required": ["type", "connection_id"],
        "properties": {
            "type": {"type": "string", "const": "github_app"},
            "connection_id": {
                "type": "string",
                "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$",
            },
        },
    }
    config = {
        "type": "object",
        "additionalProperties": False,
        "required": ["repository_url", "ref", "directory", "access"],
        "properties": {
            "repository_url": {
                "type": "string",
                "format": "uri",
                "maxLength": 256,
                "description": "HTTPS github.com repository URL, without a .git suffix.",
            },
            "ref": {"type": "string", "minLength": 1, "maxLength": 255},
            "directory": {"type": "string", "minLength": 1, "maxLength": 1024},
            "access": {"oneOf": [public, app]},
        },
    }
    assert response.json() == {
        "items": [
            {
                "type": "github",
                "supported_operations": ["validate", "create", "replace", "delete", "sync"],
                "configuration_schema": config,
            }
        ]
    }


def test_create_returns_and_persists_the_configured_source(client: TestClient) -> None:
    command = _github_source()
    created = client.post(SOURCES, json=command)

    assert created.status_code == 201
    source = created.json()
    source_id = UUID(source["id"])
    assert source == {**command, "id": str(source_id), "configuration_version": 1}
    location = created.headers["Location"]
    assert location == f"{SOURCES}/{source_id}"
    assert client.get(location).json() == source
    assert client.get(SOURCES).json() == {"items": [source]}


def test_validate_checks_repository_access_without_persisting(
    client: TestClient, checker: InMemoryAccessChecker
) -> None:
    response = client.post(VALIDATE, json=_github_source())

    assert response.status_code == 200
    assert response.json() is True
    assert len(checker.checked) == 1
    assert checker.checked[0].directory == "skills/integrations"
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get(SOURCES).json() == {"items": []}


@pytest.mark.parametrize("endpoint", [VALIDATE, SOURCES])
def test_unreadable_repository_is_rejected_without_persisting(
    client: TestClient, checker: InMemoryAccessChecker, endpoint: str
) -> None:
    checker.outcome = SkillSourceReadFailure.ACCESS_DENIED

    response = client.post(endpoint, json=_github_source())

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "access_denied"}}
    assert client.get(SOURCES).json() == {"items": []}


def test_create_rechecks_access_after_successful_validation(
    client: TestClient, checker: InMemoryAccessChecker
) -> None:
    command = _github_source()
    assert client.post(VALIDATE, json=command).status_code == 200
    checker.outcome = SkillSourceReadFailure.REF_NOT_FOUND

    response = client.post(SOURCES, json=command)

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "ref_not_found"}}
    assert client.get(SOURCES).json() == {"items": []}


def test_replacement_timeout_keeps_saved_source_and_allows_retry(
    client: TestClient, checker: InMemoryAccessChecker
) -> None:
    location = _create(client)
    original = client.get(location).json()
    command = {**_github_source(ref="release"), "expected_configuration_version": 1}
    checker.outcome = SkillSourceReadFailure.UPSTREAM_TIMED_OUT

    response = client.put(location, json=command)

    assert response.status_code == 504
    assert response.json() == {"detail": {"code": "upstream_timed_out"}}
    assert client.get(location).json() == original
    assert checker.checked[-1].ref == "release"
    checker.outcome = True
    assert client.put(location, json=command).json()["configuration_version"] == 2


@pytest.mark.parametrize(
    "field,value", [("ref", "private-value..main"), ("directory", "../private-value")]
)
def test_validate_rejects_invalid_configuration_without_echoing_input(
    validation_client: TestClient, checker: InMemoryAccessChecker, field: str, value: str
) -> None:
    response = validation_client.post(VALIDATE, json=_github_source(**{field: value}))

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "validation_error"
    assert [issue["path"].split(".")[-1] for issue in detail["issues"]] == [field]
    assert "private-value" not in response.text
    assert checker.checked == []


def test_mounted_source_rejects_private_fields_before_access_checks(
    client: TestClient, checker: InMemoryAccessChecker,
) -> None:
    command = _github_source(access={"type": "public", "private-key": "private-value"})
    response = client.post(SOURCES, json=command)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "validation_error"
    assert "private-value" not in response.text
    assert "private-key" not in response.text
    assert checker.checked == []
    assert client.get(SOURCES).json() == {"items": []}


def test_stale_replacement_is_rejected_before_access_verification(
    client: TestClient, checker: InMemoryAccessChecker
) -> None:
    location = _create(client)
    first = {**_github_source(ref="release"), "expected_configuration_version": 1}
    stale = {**_github_source(ref="other"), "expected_configuration_version": 1}
    committed = client.put(location, json=first)
    assert committed.status_code == 200
    assert committed.json()["configuration_version"] == 2

    checker.checked.clear()
    response = client.put(location, json=stale)

    assert checker.checked == []
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "skill_source_version_conflict",
        "current_configuration_version": 2,
    }
    assert client.get(location).json() == committed.json()


def test_replacement_does_not_overwrite_a_change_during_access_verification(
    client: TestClient,
) -> None:
    location = _create(client)
    source_id = UUID(client.get(location).json()["id"])
    winner = GitHubSourceDefinition.model_validate(_github_source(ref="winner"))

    class ConcurrentWriter:
        def __init__(self, store: SkillSourceConfigurationStore) -> None:
            self.store = store

        async def verify_access(self, config: GitHubSourceConfig) -> Literal[True]:
            await self.store.replace(source_id, 1, winner)
            return True

    def checker(
        store: Annotated[SkillSourceConfigurationStore, Depends(get_skill_source_store)],
    ) -> SkillSourceAccessChecker:
        return ConcurrentWriter(store)

    root = client.app
    assert isinstance(root, FastAPI)
    _admin_app(root).dependency_overrides[get_skill_source_access_checker] = checker
    response = client.put(
        location, json={**_github_source(ref="loser"), "expected_configuration_version": 1}
    )

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "skill_source_version_conflict",
        "current_configuration_version": 2,
    }
    assert client.get(location).json() == {
        **_github_source(ref="winner"), "configuration_version": 2, "id": str(source_id),
    }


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
    location = f"{SOURCES}/{uuid4()}"
    if method == "PUT":
        response = client.put(
            location, json={**_github_source(), "expected_configuration_version": 1}
        )
    else:
        response = client.get(location)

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
        _github_source(configuration_schema="private-value"),
        {**_github_source(), "supported_operations": ["private-value"]},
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
    validation_client: TestClient, command: dict[str, object], checker: InMemoryAccessChecker,
) -> None:
    response = validation_client.post(SOURCES, json=command)

    assert checker.checked == []
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "validation_error"
    assert "private-value" not in response.text
    assert "private-key" not in response.text
    assert validation_client.get(SOURCES).json() == {"items": []}


@pytest.mark.parametrize("version", [True, "1", 1.0, 0])
def test_replacement_requires_a_positive_integer_version(
    validation_client: TestClient, version: object
) -> None:
    location = _create(validation_client)
    response = validation_client.put(
        location, json={**_github_source(), "expected_configuration_version": version}
    )

    assert response.status_code == 422


def test_delete_removes_the_source_without_checking_github(
    client: TestClient, checker: InMemoryAccessChecker
) -> None:
    location = _create(client)
    checker.checked.clear()
    checker.outcome = SkillSourceReadFailure.SOURCE_UNAVAILABLE

    assert client.delete(location, params={"expected_configuration_version": 1}).status_code == 405
    source_id = location.split("/")[-1]
    command = {**DELETE_SOURCE, "source_id": source_id}
    review = client.post(REVIEWS, json=command, headers=WEB).raise_for_status().json()
    assert review["operation"] == "delete_skill_source"
    assert review["target"] == {
        "source_id": source_id, "name": "Integration skills", "configuration_version": 1,
        "publication_version": 0, "pending": "none", "grant_count": 0,
    }
    path = f"{REVIEWS}/{review['interaction_id']}"
    assert client.get(path, headers=WEB).json() == review
    response = client.post(f"{path}/decision", json={"decision": "approve"}, headers=WEB)
    assert response.raise_for_status().json()["receipt"] == {"source_id": source_id, "deleted": True}
    assert response.headers["Cache-Control"] == "no-store"
    assert checker.checked == []
    assert client.get(location).status_code == 404
    missing = client.post(REVIEWS, json=command, headers=WEB)
    assert missing.status_code == 404
    assert missing.json() == {"detail": {"code": "skill_source_not_found"}}


def test_delete_rejects_a_stale_version(client: TestClient) -> None:
    location = _create(client)
    command = {**DELETE_SOURCE, "source_id": location.split("/")[-1], "expected_configuration_version": 2**63 - 1}
    response = client.post(REVIEWS, json=command, headers=WEB)

    assert response.status_code == 409
    assert response.json() == {"detail": {"code": "skill_source_changed"}}
    assert client.get(location).status_code == 200


def test_delete_requires_a_closed_target_and_strict_version(client: TestClient) -> None:
    command = {**DELETE_SOURCE, "source_id": str(uuid4())}
    for change in (
        {"source_id": "invalid"}, {"grant_revision": "private-value"},
        {"expected_configuration_version": "1"}, {"expected_configuration_version": True},
        {"expected_configuration_version": 0}, {"expected_configuration_version": 2**63},
    ):
        response = client.post(REVIEWS, json={**command, **change}, headers=WEB)
        assert response.status_code == 422
        assert response.json() == {"detail": {"code": "invalid_action_review_request"}}
        assert response.headers["Cache-Control"] == "no-store"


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
        assert client.get(SOURCES, params={"page_size": "bad"}).status_code == status
        assert client.post(SOURCES, json=_github_source()).status_code == status
        assert client.post(VALIDATE, json=_github_source()).status_code == status
        denied = client.post(REVIEWS, json={**DELETE_SOURCE, "source_id": str(uuid4())}, headers=WEB)
        assert denied.status_code == 404
        assert denied.json() == {"detail": {"code": "not_found"}}
        assert denied.headers["Cache-Control"] == "no-store"


def test_cookie_csrf_prevents_creating_a_source(client: TestClient) -> None:
    response = client.post(
        SOURCES, json=_github_source(), headers={"Cookie": "gateway=yes"}
    )

    assert response.status_code == 403
    assert client.get(SOURCES).json() == {"items": []}


def test_cookie_csrf_prevents_deleting_a_source(client: TestClient) -> None:
    location = _create(client)
    original = client.get(location).json()

    response = client.post(
        REVIEWS, json={**DELETE_SOURCE, "source_id": original["id"]},
        headers={"Cookie": "gateway=yes", "Origin": PUBLIC_SITE_ORIGIN},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "not_found"}}
    assert client.get(location).json() == original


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
    admin = _admin_app(root)
    store = create_autospec(SkillSourceConfigurationStore, instance=True)
    store.get.return_value = ConfiguredSkillSource(
        id=UUID(original["id"]),
        configuration_version=1,
        source=GitHubSourceDefinition.model_validate(_github_source()),
    )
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


def test_openapi_documents_discovery_and_matching_source_config(
    client: TestClient,
) -> None:
    document = client.get("/api/admin/openapi.json").json()
    schemas = document["components"]["schemas"]
    paths = document["paths"]

    def component(reference: dict[str, str]) -> dict[str, Any]:
        return schemas[reference["$ref"].split("/")[-1]]

    discovery = paths["/skill-source-types"]["get"]["responses"]["200"]
    collection = component(discovery["content"]["application/json"]["schema"])
    descriptor = component(collection["properties"]["items"]["items"])
    assert set(descriptor["required"]) == {
        "type", "supported_operations", "configuration_schema",
    }
    config_schema = component(descriptor["properties"]["configuration_schema"])
    properties = component(config_schema["properties"]["properties"])
    access_schema = component(properties["properties"]["access"])
    assert len(access_schema["properties"]["oneOf"]["prefixItems"]) == 2

    sources = paths["/skill-sources"]["get"]["responses"]["200"]
    lists = sources["content"]["application/json"]["schema"]["anyOf"]
    items = [component(variant)["properties"]["items"]["items"] for variant in lists]
    assert len(items) == 2 and items[0] == items[1]
    source = component(items[0])
    assert set(source["required"]) == {"id", "name", "type", "config", "configuration_version"}
    config = component(source["properties"]["config"])
    advertised = client.get(TYPES).json()["items"][0]["configuration_schema"]
    assert advertised["required"] == config["required"]
    assert advertised["additionalProperties"] == config["additionalProperties"]
    for field in ("repository_url", "ref", "directory"):
        constraints = config["properties"][field]
        structural = {key: value for key, value in constraints.items() if key != "title"}
        assert structural.items() <= advertised["properties"][field].items()
    variants = config["properties"]["access"]["oneOf"]
    choices = advertised["properties"]["access"]["oneOf"]
    for reference, choice in zip(variants, choices, strict=True):
        variant = component(reference)
        assert choice["required"] == variant["required"]
        assert choice["additionalProperties"] == variant["additionalProperties"]
        for field, constraints in variant["properties"].items():
            assert choice["properties"][field] == {
                key: value for key, value in constraints.items() if key != "title"
            }


def test_openapi_documents_source_headers_errors_and_delete_contract(
    client: TestClient,
) -> None:
    response = client.get("/api/admin/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    post = paths["/skill-sources"]["post"]["responses"]
    put = paths["/skill-sources/{source_id}"]["put"]["responses"]

    assert "Location" in post["201"]["headers"]
    invalid_schema = post["422"]["content"]["application/json"]["schema"]
    assert {schema["$ref"].split("/")[-1] for schema in invalid_schema["anyOf"]} == {
        "ValidationFailureResponse",
        "RepositoryAccessFailureResponse",
    }
    assert put["409"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/ConflictResponse"
    )
    assert "delete" not in paths["/skill-sources/{source_id}"]
    body = paths["/action-reviews"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    deletion = next(item for item in body["oneOf"] if item["properties"]["operation"]["const"] == "delete_skill_source")
    assert set(deletion["required"]) == {"operation", "source_id", "expected_configuration_version"}
    version = deletion["properties"]["expected_configuration_version"]
    assert version["type"] == "integer"
    assert version["minimum"] == 1
    assert deletion["properties"]["source_id"]["format"] == "uuid"
