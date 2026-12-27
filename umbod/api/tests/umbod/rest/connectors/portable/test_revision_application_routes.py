import json
import re
from asyncio import CancelledError
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue
from pydantic_monty import AsyncMonty, MontyError
from starlette.routing import Mount
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from tests.support.portable_admin_applications import portable_admin_application, set_portable_authoring
from tests.support.portable_revision_application import BASELINE_SOURCE, CANDIDATE_SOURCE, RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from tests.umbod.rest.connectors.portable.admin_http import actor_headers
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.connectors.portable.contracts import PreparedPortableConnector
from umbod.core.connectors.portable.draft_validation import DraftValidationUnavailable, ValidationChecks, ValidationOutcome
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor
from umbod.core.connectors.portable.managed.http_revision import ApplyPortableRevision
from umbod.core.connectors.portable.managed.http_authentication import HeaderTokenPortableHttp
from umbod.core.connectors.portable.managed.revision_application import (
    AppliedPortableRevision, RevisionApplyError, RevisionApplyErrorCode,
)
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.system_settings import SettingsStorageUnavailable, create_system_settings_service
from umbod.core.system_settings.models import SystemSettings
from umbod.core.system_settings.ports import SettingsNotConfigured
from umbod.core.system_settings.store import DatabaseSystemSettingsStore
from umbod.infrastructure import portable_connectors
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.connectors.portable import router as portable_router
from umbod.rest.connectors.portable.dependencies import PortableRevisionAuthoring, get_portable_revision_application
from umbod.rest.connectors.portable.diagnostics import get_portable_application_failures
from umbod.portable_runtime import AdminPortableRuntime, BoundedDraftValidator
from umbod.rest.dependencies import DEPENDENCY_FACTORIES_STATE_KEY
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings
from umbod.rest.system_settings.dependencies import AuthorizedSettings
from umbod.rest.system_settings.routes import router as settings_router

_REVISION_ROUTES = [
    pytest.param("GET", "", id="active-revision"),
    pytest.param("GET", "/status", id="status"),
    pytest.param("POST", "/inspect", id="inspect"),
    pytest.param("POST", "/apply", id="apply"),
]


@pytest.fixture
def revision_runtime() -> RevisionTestRuntime:
    return RevisionTestRuntime()


@pytest.fixture
def admin_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
) -> Iterator[tuple[TestClient, ApplyPortableRevision]]:
    with _revision_client(tmp_path, monkeypatch, revision_runtime, "jwt") as (client, scenario):
        yield client, _seed_revision_scenario(client, scenario)


@pytest.fixture
def local_admin_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
) -> Iterator[tuple[TestClient, ApplyPortableRevision]]:
    with _revision_client(tmp_path, monkeypatch, revision_runtime, "simulation") as (client, scenario):
        yield client, _seed_revision_scenario(client, scenario)


@pytest.fixture(scope="module")
def revision_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(portable_router, settings_router, reuse_routes=reuse_admin_routes)


@pytest.fixture
def validation_admin_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
    revision_routes: FastApiTestApplicationFactory,
) -> Iterator[tuple[TestClient, ApplyPortableRevision]]:
    with _revision_client(tmp_path, monkeypatch, revision_runtime, "jwt", routes=revision_routes) as (client, _):
        yield client, _unseeded_revision_command()


@pytest.fixture
def validation_local_admin_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
    revision_routes: FastApiTestApplicationFactory,
) -> Iterator[tuple[TestClient, ApplyPortableRevision]]:
    with _revision_client(tmp_path, monkeypatch, revision_runtime, "simulation", routes=revision_routes) as (client, _):
        yield client, _unseeded_revision_command()


@pytest.fixture
def unseeded_jwt_revision_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
) -> Iterator[tuple[TestClient, ApplyPortableRevision]]:
    with _revision_client(tmp_path, monkeypatch, revision_runtime, "jwt") as (client, _):
        yield client, _unseeded_revision_command()


def _unseeded_revision_command() -> ApplyPortableRevision:
    return ApplyPortableRevision(
        connector_id=uuid4(), candidate_revision_id=uuid4(), expected_active_revision_id=uuid4(),
    )


def _seed_revision_scenario(client: TestClient, scenario: RevisionApplyScenario) -> ApplyPortableRevision:
    assert client.portal is not None
    _, _, command = client.portal.call(prepare_apply_scenario, scenario)
    return command


@contextmanager
def _revision_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
    mode: Literal["jwt", "simulation"], *, routes: FastApiTestApplicationFactory | None = None,
) -> Iterator[tuple[TestClient, RevisionApplyScenario]]:
    deployment = tmp_path / "availability.json"
    deployment.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    settings = APISettings(
        rest={"metrics_enabled": False},
        runtime={"profile": "local", "auth": "dev"},
        admin_authentication={
            "mode": mode, "environment": "development", "jwt_header_name": "Authorization",
            "simulated_admin": True, "simulated_user_id": "revision-admin",
        },
        endpoints={"site_base_url": "https://site.example.com"},
        connector_security={"configuration_secret": "test-revision-secret"},
    )
    runtime = revision_runtime
    validator = BoundedDraftValidator(runtime)

    async def open_validator(self: AdminPortableRuntime) -> BoundedDraftValidator:
        return validator

    async def prepare(self: AdminPortableRuntime, source: str) -> PreparedPortableConnector:
        return await runtime.prepare(source)

    async def check_configuration(
        self: AdminPortableRuntime, connector: PreparedPortableConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        return await runtime.check_configuration(connector, configuration)

    monkeypatch.setattr(AdminPortableRuntime, "draft_validator", open_validator)
    monkeypatch.setattr(AdminPortableRuntime, "prepare", prepare)
    monkeypatch.setattr(AdminPortableRuntime, "check_configuration", check_configuration)
    if routes is not None:
        with TestClient(portable_admin_application(routes.create(), settings)) as client:
            persistence = client.app_state[DEPENDENCY_FACTORIES_STATE_KEY].persistence_runtime
            yield client, RevisionApplyScenario(persistence.database, runtime)
        return
    persistence = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, persistence, [])
    with TestClient(create_app_with_dependency_factories(factories)) as client:
        yield client, RevisionApplyScenario(persistence.database, runtime)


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


@pytest.mark.parametrize("method,suffix", _REVISION_ROUTES)
@pytest.mark.parametrize("claims", [
    pytest.param({"sub": "admin"}, id="missing-issuer"),
    pytest.param({"iss": "https://example.test"}, id="missing-subject"),
    pytest.param({"iss": " ", "sub": "admin"}, id="blank-issuer"),
    pytest.param({"iss": "https://example.test", "sub": " "}, id="blank-subject"),
])
def test_revision_routes_reject_admin_without_stable_identity(
    unseeded_jwt_revision_client: tuple[TestClient, ApplyPortableRevision], method: str, suffix: str, claims: dict[str, str],
) -> None:
    client, command = unseeded_jwt_revision_client
    token = json.dumps({"signature": "trusted", "claims": {**claims, "groups": ["umbod-admins"]}})

    denied = client.request(
        method, f"{_revision_endpoint(command)}{suffix}", json=_body(command),
        headers={"Authorization": f"Bearer {token}"},
    )

    assert denied.status_code == 401
    assert denied.json() == {"detail": "Unauthorized"}


@pytest.mark.parametrize("method,suffix", _REVISION_ROUTES)
def test_revision_routes_reject_nonadmin_with_stable_identity(
    unseeded_jwt_revision_client: tuple[TestClient, ApplyPortableRevision], method: str, suffix: str,
) -> None:
    client, command = unseeded_jwt_revision_client
    token = json.dumps({"signature": "trusted", "claims": {
        "iss": "https://example.test", "sub": "member", "groups": ["other"],
    }})

    denied = client.request(
        method, f"{_revision_endpoint(command)}{suffix}", json=_body(command),
        headers={"Authorization": f"Bearer {token}"},
    )

    assert denied.status_code == 403
    assert denied.json() == {"detail": "Forbidden"}


@pytest.mark.parametrize("method,suffix", _REVISION_ROUTES)
def test_revision_routes_reject_requests_without_authenticated_caller(
    unseeded_jwt_revision_client: tuple[TestClient, ApplyPortableRevision], method: str, suffix: str,
) -> None:
    client, command = unseeded_jwt_revision_client

    denied = client.request(
        method, f"{_revision_endpoint(command)}{suffix}", json=_body(command),
        headers={"X-Forwarded-Issuer": "https://example.test", "X-Forwarded-User": "admin"},
    )

    assert denied.status_code == 401
    assert denied.json() == {"detail": "Unauthorized"}


@pytest.mark.parametrize("method,suffix", _REVISION_ROUTES)
def test_revision_routes_accept_stable_local_admin_from_authentication_middleware(
    local_admin_client: tuple[TestClient, ApplyPortableRevision], method: str, suffix: str,
) -> None:
    client, command = local_admin_client
    set_portable_authoring(client, True, {})

    response = client.request(method, f"{_revision_endpoint(command)}{suffix}", json=_body(command))

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    active = command.candidate_revision_id if suffix == "/apply" else command.expected_active_revision_id
    assert response.json()["active_revision_id"] == str(active)


def test_same_schema_implementation_switch_invalidates_configuration_revision(
    local_admin_client: tuple[TestClient, ApplyPortableRevision], revision_runtime: RevisionTestRuntime,
) -> None:
    client, command = local_admin_client
    revision_runtime.manifests[CANDIDATE_SOURCE] = revision_runtime.manifests[BASELINE_SOURCE]
    set_portable_authoring(client, True, {})
    url = f"/api/admin/connectors/portable/{command.connector_id}/configuration"
    before = client.get(url).raise_for_status().json()
    client.post(_endpoint(command), json=_body(command)).raise_for_status()
    after = client.get(url).raise_for_status().json()
    assert after["schema"] == before["schema"]
    assert after["values"] == before["values"]
    assert after["revision"] != before["revision"]
    stale = {"configuration": {"workspace": "stale"}, "expected_revision": before["revision"]}
    save = {
        **stale, "expected_active_revision_id": after["http_authentication"]["active_revision_id"],
        "http_targets": {}, "expected_http_versions": {},
    }
    assert client.put(url, json=save).status_code == 409
    assert client.post(f"{url}/validations", json=stale).status_code == 409
    assert client.get(url).json() == after


def test_active_revision_returns_not_found_for_unknown_connector(
    admin_client: tuple[TestClient, ApplyPortableRevision],
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject

    missing = client.get(_revision_endpoint(command).replace(str(command.connector_id), str(uuid4())), headers=actor_headers("umbod-admins"))

    assert missing.status_code == 404
    assert missing.json() == {"detail": {"code": "portable_connector_not_found"}}


def test_apply_requires_authoring_enabled(admin_client: tuple[TestClient, ApplyPortableRevision]) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject

    denied = client.post(_endpoint(command), json=_body(command), headers=actor_headers("umbod-admins"))

    assert denied.status_code == 409
    assert denied.json() == {"detail": {"code": "portable_drafts_disabled"}}


@pytest.mark.parametrize("body", [
    {"candidate_revision_id": "not-a-uuid", "expected_active_revision_id": "not-a-uuid"},
    {"candidate_revision_id": str(uuid4()), "expected_active_revision_id": str(uuid4()), "source": "not returned"},
    [],
])
def test_apply_rejects_malformed_body(
    validation_admin_client: tuple[TestClient, ApplyPortableRevision], body: object,
) -> None:
    client, command = validation_admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    set_portable_authoring(client, True, headers)

    denied = client.post(_endpoint(command), json=body, headers=headers)

    assert denied.status_code == 422
    assert denied.json() == {"detail": {"code": "invalid_portable_request"}}


@pytest.mark.parametrize("requirement,metadata,credentials", [
    ("unspecified", {"authentication_type": "bearer"}, {"bearer_token": "private-token"}),
    ("oauth2", {"authentication_type": "oauth2", "token_endpoint": "https://auth.example/token", "scopes": ["issues:read"]},
     {"client_id": "private-client", "client_secret": "private-token"}),
])
def test_inspect_then_apply_configures_new_http_target_without_returning_credentials(
    local_admin_client: tuple[TestClient, ApplyPortableRevision], revision_runtime: RevisionTestRuntime,
    requirement: str, metadata: dict[str, object], credentials: dict[str, str],
) -> None:
    client, command = local_admin_client
    candidate = revision_runtime.manifests[CANDIDATE_SOURCE]
    scopes = metadata.get("scopes", [])
    declaration = {"description": "Find issues", "authentication": requirement, "scopes": scopes}
    revision_runtime.manifests[CANDIDATE_SOURCE] = candidate.model_copy(update={
        "http_targets": {"issues": "Find issues" if requirement == "unspecified" else declaration},
    })
    set_portable_authoring(client, True, {})

    inspection = client.post(f"{_revision_endpoint(command)}/inspect", json=_body(command))

    assert inspection.status_code == 200
    dependencies = inspection.json()["dependencies"]
    review_id = dependencies["review_id"]
    assert re.fullmatch("[a-f0-9]{64}", review_id)
    target = {"target_id": "issues", "description": "Find issues", "token_headers": {}, "scopes": scopes}
    assert dependencies == {
        "review_id": review_id,
        "raw_http": True,
        "operations": [],
        "targets": [{
            **target, "authentication": requirement, "action": "configure", "origin": None, "binding_exists": False,
            "authentication_type": None, "token_endpoint": None, "approved_scopes": [],
        }],
    }

    metadata = {"origin": "https://issues.example", **metadata}
    applied = client.post(_endpoint(command), json={
        **_body(command), "review_id": review_id,
        "http_authentication": {"issues": {**metadata, **credentials}},
    })

    assert applied.status_code == 200
    assert all(value not in applied.text for value in credentials.values())
    form = client.get(f"/api/admin/connectors/portable/{command.connector_id}/configuration").raise_for_status()
    authentication = form.json()["http_authentication"]
    assert authentication == {
        "active_revision_id": str(command.candidate_revision_id),
        "targets": [{
            **target, "authentication_requirement": requirement, "authentication": metadata,
            "version": str(UUID(authentication["targets"][0]["version"])),
        }],
    }


@pytest.mark.parametrize("operation,fields", [
    ("inspect", {"review_id": "a" * 64}),
    ("inspect", {"http_authentication": {}}),
    ("apply", {"review_id": "A" * 64}),
    ("apply", {"http_authentication": {"issues": {
        "origin": "https://issues.example", "authentication_type": "oauth2",
        "client_id": "client", "client_secret": "private-token", "token_endpoint": "http://auth.example/token", "scopes": [],
    }}}),
    ("apply", {"http_authentication": {"issues": {
        "origin": "https://issues.example", "authentication_type": "bearer", "bearer_token": "private-token\n",
    }}}),
    ("apply", {"http_authentication": {"issues": {
        "origin": "https://issues.example", "authentication_type": "header_token",
        "header_tokens": {"access": "private-token"}, "expected_active_revision_id": str(uuid4()),
    }}}),
])
def test_revision_rejects_invalid_review_fields_without_exposing_credentials(
    validation_local_admin_client: tuple[TestClient, ApplyPortableRevision], operation: str,
    fields: dict[str, object], caplog: pytest.LogCaptureFixture,
) -> None:
    client, command = validation_local_admin_client
    set_portable_authoring(client, True, {})

    response = client.post(f"{_revision_endpoint(command)}/{operation}", json={**_body(command), **fields})

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_portable_request"}}
    assert "private-token" not in caplog.text


def test_apply_accepts_all_target_token_slots(local_admin_client: tuple[TestClient, ApplyPortableRevision]) -> None:
    client, command = local_admin_client
    token = "x" * 4096
    slots = {f"slot_{i}": token for i in range(16)}
    targets = {
        f"target_{i}": {"origin": "https://issues.example", "authentication_type": "header_token", "header_tokens": slots}
        for i in range(16)
    }
    received: list[ApplyPortableRevision] = []

    class RecordingApplication:
        async def apply(self, author: AdministratorDraftAuthor, command: ApplyPortableRevision) -> AppliedPortableRevision:
            received.append(command)
            return AppliedPortableRevision(command.connector_id, command.expected_active_revision_id, command.candidate_revision_id)

    _admin_app(client).dependency_overrides[get_portable_revision_application] = RecordingApplication
    applied = client.post(_endpoint(command), json={**_body(command), "review_id": "b" * 64, "http_authentication": targets})

    assert applied.status_code == 200
    assert token not in applied.text
    assert received[0].review_id == "b" * 64
    assert received[0].http_authentication.keys() == targets.keys()
    for authentication in received[0].http_authentication.values():
        assert isinstance(authentication, HeaderTokenPortableHttp)
        assert {name: value.get_secret_value() for name, value in authentication.header_tokens.items()} == slots


def test_apply_success_and_stale_retry_use_sanitized_contract(admin_client: tuple[TestClient, ApplyPortableRevision]) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    set_portable_authoring(client, True, headers)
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
    set_portable_authoring(client, False, headers)
    current = client.get(_revision_endpoint(command), headers=headers)
    assert current.status_code == 200
    assert current.json() == {"active_revision_id": str(command.candidate_revision_id)}
    set_portable_authoring(client, True, headers)
    retry = client.post(_endpoint(command), json=_body(command), headers=headers)
    assert retry.status_code == 409
    assert retry.json() == {"detail": {"code": "portable_active_revision_changed"}}
    assert client.post(f"/api/admin/connectors/portable/{command.connector_id}/unpublish", headers=headers).status_code == 200
    unpublished = client.get(_revision_endpoint(command), headers=headers)
    assert unpublished.status_code == 200
    assert unpublished.json() == {"active_revision_id": str(command.candidate_revision_id)}


def test_status_uses_metadata_even_when_validator_cannot_open(
    admin_client: tuple[TestClient, ApplyPortableRevision], monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    endpoint = f"{_revision_endpoint(command)}/status"

    async def unavailable_validator(self: AdminPortableRuntime) -> BoundedDraftValidator:
        pytest.fail("status must not open the draft validator")

    monkeypatch.setattr(AdminPortableRuntime, "draft_validator", unavailable_validator)
    expected = {
        "active_revision_id": str(command.expected_active_revision_id),
        "candidate_revision_id": None,
        "published": True,
        "authoring_enabled": False,
    }
    disabled = client.get(endpoint, headers=headers)
    assert disabled.status_code == 200
    assert disabled.json() == expected

    set_portable_authoring(client, True, headers)
    enabled = client.get(endpoint, headers=headers)
    assert enabled.status_code == 200
    assert enabled.headers["Cache-Control"] == "no-store"
    assert enabled.json() == {**expected, "candidate_revision_id": str(command.candidate_revision_id), "authoring_enabled": True}

    assert client.post(f"/api/admin/connectors/portable/{command.connector_id}/unpublish", headers=headers).status_code == 200
    unpublished = client.get(endpoint, headers=headers)
    assert unpublished.status_code == 200
    assert unpublished.json() == {**expected, "published": False, "authoring_enabled": True}


@pytest.mark.parametrize("action", ["status", "inspect", "apply"])
def test_revision_operations_do_not_report_storage_failure_as_authoring_disabled(
    admin_client: tuple[TestClient, ApplyPortableRevision], monkeypatch: pytest.MonkeyPatch, action: str,
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")

    async def unavailable(self: DatabaseSystemSettingsStore) -> SystemSettings | SettingsNotConfigured:
        raise SettingsStorageUnavailable() from RuntimeError("private storage diagnostics")

    monkeypatch.setattr(DatabaseSystemSettingsStore, "read", unavailable)
    method = "GET" if action == "status" else "POST"
    response = client.request(method, f"{_revision_endpoint(command)}/{action}", json=_body(command), headers=headers)

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "portable_revision_apply_unavailable"}}
    assert client.get(_revision_endpoint(command), headers=headers).json() == {
        "active_revision_id": str(command.expected_active_revision_id),
    }


@pytest.mark.parametrize("action", ["inspect", "apply"])
@pytest.mark.parametrize("failure_type", [OSError, MontyError, RuntimeError])
def test_revision_validator_startup_failure_leaves_active_revision_unchanged(
    admin_client: tuple[TestClient, ApplyPortableRevision], monkeypatch: pytest.MonkeyPatch,
    action: str, failure_type: type[Exception],
) -> None:
    client, command = admin_client
    overrides = _admin_app(client).dependency_overrides
    overrides[get_caller_context] = _verified_subject
    captured: list[ApplicationFailure] = []
    overrides[get_portable_application_failures]().connect("test.portable.startup", captured.append)
    headers = actor_headers("umbod-admins")
    set_portable_authoring(client, True, headers)
    private_detail = "private validator startup diagnostics"

    @asynccontextmanager
    async def fail(*, max_processes: int) -> AsyncIterator[None]:
        assert max_processes == 1
        if failure_type is MontyError:
            async with AsyncMonty(max_processes=1) as pool, pool.checkout() as session:
                await session.feed_run(f"def invalid(  # {private_detail}")
        else:
            raise failure_type(private_detail)
        pytest.fail("the simulated pool must not open")
        yield

    async def open_failing_validator(_runtime: AdminPortableRuntime) -> BoundedDraftValidator:
        async with portable_connectors.open_portable_draft_validator(max_processes=1, deadline_seconds=8.0) as validator:
            return BoundedDraftValidator(validator)

    with monkeypatch.context() as patch:
        patch.setattr(portable_connectors, "AsyncMonty", fail)
        patch.setattr(AdminPortableRuntime, "draft_validator", open_failing_validator)
        response = client.post(f"{_revision_endpoint(command)}/{action}", headers=headers, json=_body(command))

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "portable_revision_apply_unavailable"}}
    assert [event.kind for event in captured] == [ApplicationFailureKind.PORTABLE_DRAFT_VALIDATION_STARTUP]
    assert private_detail not in repr(captured)
    assert client.get(_revision_endpoint(command), headers=headers).json() == {
        "active_revision_id": str(command.expected_active_revision_id),
    }
    assert client.post(f"{_revision_endpoint(command)}/{action}", headers=headers, json=_body(command)).status_code == 200


@pytest.mark.parametrize("action", ["inspect", "apply"])
@pytest.mark.parametrize("failure_type", [ValueError, RuntimeError])
def test_revision_dependency_does_not_translate_unexpected_validator_defect(
    admin_client: tuple[TestClient, ApplyPortableRevision], monkeypatch: pytest.MonkeyPatch,
    action: str, failure_type: type[Exception],
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    set_portable_authoring(client, True, headers)
    failure = failure_type("unexpected validator construction defect")

    async def fail(_runtime: AdminPortableRuntime) -> BoundedDraftValidator:
        raise failure

    monkeypatch.setattr(AdminPortableRuntime, "draft_validator", fail)
    with pytest.raises(failure_type) as raised:
        client.post(f"{_revision_endpoint(command)}/{action}", headers=headers, json=_body(command))

    assert raised.value is failure


@pytest.mark.asyncio
async def test_validator_opening_preserves_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    cancellation = CancelledError('validator opening cancelled')

    @asynccontextmanager
    async def cancelled_pool(*, max_processes: int) -> AsyncIterator[None]:
        if max_processes == 1:
            raise cancellation
        yield

    monkeypatch.setattr(portable_connectors, 'AsyncMonty', cancelled_pool)
    with pytest.raises(CancelledError) as raised:
        async with portable_connectors.open_portable_draft_validator(max_processes=1, deadline_seconds=8.0):
            pytest.fail('cancelled pool must not open')
    assert raised.value is cancellation


class FailingReadiness:
    def __init__(self, failure: BaseException) -> None:
        self._failure = failure

    async def ensure_ready(self) -> None:
        raise self._failure


def _authoring_with_failed_readiness(failure: BaseException) -> PortableRevisionAuthoring:
    return PortableRevisionAuthoring(AuthorizedSettings(
        actor="administrator",
        service=create_system_settings_service(create_inmemory_runtime().database),
        readiness=FailingReadiness(failure),
    ))


@pytest.mark.asyncio
async def test_revision_authoring_reports_settings_readiness_failure_as_unavailable() -> None:
    authoring = _authoring_with_failed_readiness(PersistenceStartupError("private readiness diagnostics"))

    with pytest.raises(RevisionApplyError) as failure:
        await authoring.enabled()

    assert failure.value.code is RevisionApplyErrorCode.UNAVAILABLE


@pytest.mark.asyncio
async def test_revision_authoring_preserves_settings_readiness_cancellation() -> None:
    cancellation = CancelledError()
    authoring = _authoring_with_failed_readiness(cancellation)

    with pytest.raises(CancelledError) as failure:
        await authoring.enabled()

    assert failure.value is cancellation


def test_inspect_returns_only_reviewed_pair_and_allowlisted_changes(
    admin_client: tuple[TestClient, ApplyPortableRevision],
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    endpoint = f"{_revision_endpoint(command)}/inspect"
    set_portable_authoring(client, True, headers)

    response = client.post(endpoint, json=_body(command), headers=headers)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "active_revision_id": str(command.expected_active_revision_id),
        "candidate_revision_id": str(command.candidate_revision_id),
        "tools": {"added": [], "removed": [], "changed": [{"operation_name": "greet", "fields": [
            {"field": "description", "before": "Original tool", "after": "Candidate tool"},
            {"field": "input_schema", "before": {"type": "object"}, "after": {
                "type": "object", "properties": {"recipient": {"type": "string"}}, "required": ["recipient"],
            }},
            {"field": "output_schema", "before": None, "after": {"type": "string"}},
        ]}]},
        "configuration": {"schema_changed": True, "saved_configuration": "retained"},
        "blockers": [],
        "prompts": "unsupported",
        "resources": "unsupported",
        "runtime_checks": "not_run",
    }


@pytest.mark.parametrize("case,status,code", [
    ("disabled", 409, "portable_drafts_disabled"),
    ("unpublished", 409, "portable_revision_apply_not_eligible"),
    ("stale", 409, "portable_active_revision_changed"),
    ("same", 409, "portable_candidate_already_active"),
    ("missing", 404, "portable_candidate_not_found"),
    ("invalid", 422, "portable_candidate_invalid"),
    ("unavailable", 503, "portable_revision_apply_unavailable"),
])
def test_inspect_rejection_uses_sanitized_error_envelope(
    admin_client: tuple[TestClient, ApplyPortableRevision], revision_runtime: RevisionTestRuntime,
    case: str, status: int, code: str,
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    if case != "disabled":
        set_portable_authoring(client, True, headers)
    body = _body(command)
    match case:
        case "unpublished":
            assert client.post(f"/api/admin/connectors/portable/{command.connector_id}/unpublish", headers=headers).status_code == 200
        case "stale":
            assert client.post(_endpoint(command), json=body, headers=headers).status_code == 200
        case "same":
            body["candidate_revision_id"] = body["expected_active_revision_id"]
        case "missing":
            body["candidate_revision_id"] = str(uuid4())
        case "invalid":
            revision_runtime.validation_overrides[CANDIDATE_SOURCE] = ValidationOutcome(
                "invalid", ValidationChecks("failed", "not_checked", "not_checked", "not_checked"), (), False,
            )
        case "unavailable":
            revision_runtime.validation_overrides[CANDIDATE_SOURCE] = DraftValidationUnavailable("private failure")

    response = client.post(f"{_revision_endpoint(command)}/inspect", json=body, headers=headers)

    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": code}}


@pytest.mark.parametrize("operation", ["inspect", "apply"])
def test_revision_rejects_oversized_pair_without_credentials(
    validation_local_admin_client: tuple[TestClient, ApplyPortableRevision], operation: str,
) -> None:
    client, command = validation_local_admin_client
    set_portable_authoring(client, True, {})
    content = json.dumps(_body(command)).ljust(1025)

    response = client.post(f"{_revision_endpoint(command)}/{operation}", content=content)

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_portable_request"}}


@pytest.mark.parametrize("content", [
    '{"candidate_revision_id":"invalid"}',
    '{"candidate_revision_id":1,"candidate_revision_id":2}',
])
def test_inspect_rejects_malformed_body(
    validation_admin_client: tuple[TestClient, ApplyPortableRevision], content: str,
) -> None:
    client, command = validation_admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    set_portable_authoring(client, True, headers)

    response = client.post(f"{_revision_endpoint(command)}/inspect", content=content, headers=headers)

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_portable_request"}}
