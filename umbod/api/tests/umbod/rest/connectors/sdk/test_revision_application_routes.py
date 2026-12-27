import json
import re
from asyncio import CancelledError
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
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
from tests.support.sdk_configuration import save_settings
from tests.support.sdk_revision_application import SAVED_VALUES, mark_configuration_ready
from tests.support.sdk_admin_applications import sdk_admin_application, set_sdk_authoring
from tests.support.sdk_revision_application import BASELINE_SOURCE, CANDIDATE_SOURCE, RevisionApplyScenario, RevisionTestRuntime, mixed_revision, prepare_apply_scenario
from tests.umbod.rest.connectors.sdk.admin_http import actor_headers
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.connectors.sdk.contracts import PreparedSdkConnector
from umbod.core.connectors.sdk.draft_validation import DraftValidationUnavailable, ValidationChecks, ValidationOutcome
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor
from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.connectors.sdk.setup import PrepareSetup, WaitingForUser, create_sdk_setup, utc_now
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision
from umbod.core.connectors.sdk.managed.http_authentication import HeaderTokenSdkHttp
from umbod.core.connectors.sdk.managed.revision_application import (
    AppliedSdkRevision, RevisionApplyError, RevisionApplyErrorCode,
)
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.system_settings import SettingsStorageUnavailable, create_system_settings_service
from umbod.core.system_settings.models import SystemSettings
from umbod.core.system_settings.ports import SettingsNotConfigured
from umbod.core.system_settings.store import DatabaseSystemSettingsStore
from umbod.infrastructure import sdk_connectors
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.connectors.sdk import router as sdk_router
from umbod.rest.connectors.sdk.dependencies import SdkRevisionAuthoring, get_sdk_revision_application
from umbod.rest.connectors.sdk.diagnostics import get_sdk_application_failures
from umbod.sdk_runtime import AdminSdkRuntime, BoundedDraftValidator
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
    monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
) -> Iterator[tuple[TestClient, ApplySdkRevision]]:
    with _revision_client(monkeypatch, revision_runtime, "jwt") as (client, scenario):
        yield client, _seed_revision_scenario(client, scenario)


@pytest.fixture
def local_admin_client(
    monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
) -> Iterator[tuple[TestClient, ApplySdkRevision]]:
    with _revision_client(monkeypatch, revision_runtime, "simulation") as (client, scenario):
        yield client, _seed_revision_scenario(client, scenario)


@pytest.fixture(scope="module")
def revision_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(sdk_router, settings_router, reuse_routes=reuse_admin_routes)


@pytest.fixture
def validation_admin_client(
    monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
    revision_routes: FastApiTestApplicationFactory,
) -> Iterator[tuple[TestClient, ApplySdkRevision]]:
    with _revision_client(monkeypatch, revision_runtime, "jwt", routes=revision_routes) as (client, _):
        yield client, _unseeded_revision_command()


@pytest.fixture
def validation_local_admin_client(
    monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
    revision_routes: FastApiTestApplicationFactory,
) -> Iterator[tuple[TestClient, ApplySdkRevision]]:
    with _revision_client(monkeypatch, revision_runtime, "simulation", routes=revision_routes) as (client, _):
        yield client, _unseeded_revision_command()


@pytest.fixture
def unseeded_jwt_revision_client(
    monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
) -> Iterator[tuple[TestClient, ApplySdkRevision]]:
    with _revision_client(monkeypatch, revision_runtime, "jwt") as (client, _):
        yield client, _unseeded_revision_command()


def _unseeded_revision_command() -> ApplySdkRevision:
    return ApplySdkRevision(
        connector_id=uuid4(), candidate_revision_id=uuid4(), expected_active_revision_id=uuid4(),
    )


def _seed_revision_scenario(client: TestClient, scenario: RevisionApplyScenario) -> ApplySdkRevision:
    assert client.portal is not None
    _, _, command = client.portal.call(prepare_apply_scenario, scenario)
    return command


@contextmanager
def _revision_client(
    monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
    mode: Literal["jwt", "simulation"], *, routes: FastApiTestApplicationFactory | None = None,
) -> Iterator[tuple[TestClient, RevisionApplyScenario]]:
    settings = APISettings(
        rest={"metrics_enabled": False},
        runtime={"profile": "local", "auth": "dev"},
        admin_authentication={
            "mode": mode, "environment": "development", "jwt_header_name": "Authorization",
            "simulated_admin": True, "simulated_user_id": "revision-admin",
        },
        endpoints={"site_base_url": "https://site.example.com"},
        connector_security={"configuration_secret": "test-revision-secret", "approval_state_key": "revision-approval-key"},
    )
    runtime = revision_runtime
    validator = BoundedDraftValidator(runtime)

    async def open_validator(self: AdminSdkRuntime) -> BoundedDraftValidator:
        return validator

    async def prepare(self: AdminSdkRuntime, source: str) -> PreparedSdkConnector:
        return await runtime.prepare(source)

    async def check_configuration(
        self: AdminSdkRuntime, connector: PreparedSdkConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        return await runtime.check_configuration(connector, configuration)

    monkeypatch.setattr(AdminSdkRuntime, "draft_validator", open_validator)
    monkeypatch.setattr(AdminSdkRuntime, "prepare", prepare)
    monkeypatch.setattr(AdminSdkRuntime, "check_configuration", check_configuration)
    if routes is not None:
        with TestClient(sdk_admin_application(routes.create(), settings)) as client:
            persistence = client.app_state[DEPENDENCY_FACTORIES_STATE_KEY].persistence_runtime
            yield client, RevisionApplyScenario(persistence.database, runtime)
        return
    persistence = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, persistence)
    with TestClient(create_app_with_dependency_factories(factories)) as client:
        yield client, RevisionApplyScenario(persistence.database, runtime)


def _admin_app(client: TestClient) -> FastAPI:
    return next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/admin")


def _verified_subject() -> CallerContext:
    return CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://example.test"), subject="second"),
    )


def _revision_endpoint(command: ApplySdkRevision) -> str:
    return f"/api/admin/connectors/sdk/{command.connector_id}/revision"


def _endpoint(command: ApplySdkRevision) -> str:
    return f"{_revision_endpoint(command)}/apply"


def _body(command: ApplySdkRevision) -> dict[str, str]:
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
    unseeded_jwt_revision_client: tuple[TestClient, ApplySdkRevision], method: str, suffix: str, claims: dict[str, str],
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
    unseeded_jwt_revision_client: tuple[TestClient, ApplySdkRevision], method: str, suffix: str,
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
    unseeded_jwt_revision_client: tuple[TestClient, ApplySdkRevision], method: str, suffix: str,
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
    local_admin_client: tuple[TestClient, ApplySdkRevision], method: str, suffix: str,
) -> None:
    client, command = local_admin_client
    set_sdk_authoring(client, True, {})

    response = client.request(method, f"{_revision_endpoint(command)}{suffix}", json=_body(command))

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    active = command.candidate_revision_id if suffix == "/apply" else command.expected_active_revision_id
    assert response.json()["active_revision_id"] == str(active)


def test_same_schema_implementation_switch_invalidates_configuration_revision(
    local_admin_client: tuple[TestClient, ApplySdkRevision], revision_runtime: RevisionTestRuntime,
) -> None:
    client, command = local_admin_client
    revision_runtime.manifests[CANDIDATE_SOURCE] = revision_runtime.manifests[BASELINE_SOURCE]
    set_sdk_authoring(client, True, {})
    url = f"/api/admin/connectors/sdk/{command.connector_id}/configuration"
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
    response = client.post(
        "/api/admin/action-reviews/sdk-bindings",
        headers={"Origin": "https://site.example.com", "X-Umbod-Web-Request": "1"},
        json={"operation": "save_sdk_bindings", "connector_id": str(command.connector_id), "changes": save},
    )
    assert response.status_code == 409
    assert response.json() == {"detail": {"code": "sdk_binding_changed"}}
    assert client.post(f"{url}/validations", json=stale).status_code == 409
    assert client.get(url).json() == after


def test_active_revision_returns_not_found_for_unknown_connector(
    admin_client: tuple[TestClient, ApplySdkRevision],
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject

    missing = client.get(_revision_endpoint(command).replace(str(command.connector_id), str(uuid4())), headers=actor_headers("umbod-admins"))

    assert missing.status_code == 404
    assert missing.json() == {"detail": {"code": "sdk_connector_not_found"}}


class _GreetingPackage:
    def __init__(self, source: str) -> None:
        self.source = source

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {package.directories[0]: self.source}


async def _prepare_installed_setup(scenario: RevisionApplyScenario) -> WaitingForUser:
    package = InstalledPackage("example-tools", "/private/package.dist-info", ("greeter",))
    await reconcile_installed(scenario.database, InstalledSelection(1, (package,)), scenario.runtime, _GreetingPackage(CANDIDATE_SOURCE))
    connector, = await scenario.catalog.list_connectors()
    active = await scenario.catalog.read_active_revision_id(connector.connector_id)
    setup = create_sdk_setup(scenario.database, scenario.http, clock=utc_now)
    review = await setup.prepare(PrepareSetup(connector.connector_id, active, (), uuid4(), SAVED_VALUES))
    assert isinstance(review, WaitingForUser)
    return review


def test_installed_setup_can_be_published_with_authoring_disabled(
    monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
) -> None:
    with _revision_client(monkeypatch, revision_runtime, "simulation") as (client, scenario):
        assert client.portal is not None
        headers = {"Origin": "https://site.example.com", "X-Umbod-Web-Request": "1"}
        set_sdk_authoring(client, False, headers)
        review = client.portal.call(_prepare_installed_setup, scenario)
        proposal = f"/api/admin/connector-proposals/{review.setup_id}"
        approval = {"configuration": SAVED_VALUES, "http_targets": {}}
        assert client.get(proposal, headers={"Origin": "https://foreign.example"}).status_code == 404
        assert client.post(f"{proposal}/approve", json=approval).status_code == 404
        assert client.get(proposal, headers=headers).raise_for_status().json()["status"] == "waiting_for_user"
        approved = client.post(f"{proposal}/approve", headers=headers, json=approval).raise_for_status()
        assert approved.json() == {"status": "ready", "connector_id": str(review.connector_id), "published": False}
        url = f"/api/admin/connectors/sdk/setup/{review.setup_id}/publish"
        body = {"connector_id": str(review.connector_id), "active_revision_id": str(review.active_revision_id)}
        assert client.post(url, json=body).status_code == 404
        assert client.post(url, headers=headers, json=body).status_code == 204
        assert client.get(proposal, headers=headers).raise_for_status().json() == {**approved.json(), "published": True}


def test_cancelled_installed_setup_cannot_be_approved_with_authoring_disabled(
    monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
) -> None:
    with _revision_client(monkeypatch, revision_runtime, "simulation") as (client, scenario):
        assert client.portal is not None
        headers = {"Origin": "https://site.example.com", "X-Umbod-Web-Request": "1"}
        set_sdk_authoring(client, False, headers)
        review = client.portal.call(_prepare_installed_setup, scenario)
        proposal = f"/api/admin/connector-proposals/{review.setup_id}"
        assert client.post(f"{proposal}/cancel").status_code == 404
        cancelled = client.post(f"{proposal}/cancel", headers=headers).raise_for_status()
        assert cancelled.json() == {"status": "needs_attention", "reason": "cancelled"}
        approval = {"configuration": SAVED_VALUES, "http_targets": {}}
        replay = client.post(f"{proposal}/approve", headers=headers, json=approval).raise_for_status()
        assert replay.json() == cancelled.json()
        assert not revision_runtime.checked


async def _install_revisions(scenario: RevisionApplyScenario) -> UUID:
    package = InstalledPackage("example-tools", "/private/package.dist-info", ("greeter",))
    for generation, source in enumerate((BASELINE_SOURCE, CANDIDATE_SOURCE), start=1):
        result = await reconcile_installed(
            scenario.database, InstalledSelection(generation, (package,)), scenario.runtime, _GreetingPackage(source),
        )
        assert result is ReconcileResult.APPLIED
    connector, = await scenario.catalog.list_connectors()
    await save_settings(scenario.database, connector.connector_id, SAVED_VALUES)
    await mark_configuration_ready(scenario.database, connector.connector_id)
    publishing = await create_connector_publishing_store(scenario.database)
    await publishing.publish_connector(sdk_permission_id(connector.connector_id))
    return connector.connector_id


def test_installed_revision_access_requires_administrator_but_not_authoring(
    monkeypatch: pytest.MonkeyPatch, revision_runtime: RevisionTestRuntime,
) -> None:
    with _revision_client(monkeypatch, revision_runtime, "jwt") as (client, scenario):
        assert client.portal is not None
        identifier = client.portal.call(_install_revisions, scenario)
        _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
        headers = actor_headers("umbod-admins")
        set_sdk_authoring(client, False, headers)
        url = f"/api/admin/connectors/sdk/{identifier}/revision"
        inventory = "/api/admin/connectors/inventory"
        rows = client.get(inventory, params={"kind": "sdk"}, headers=headers).raise_for_status().json()
        row, = rows["items"][0]["connectors"]
        detail = client.get(f"{inventory}/sdk/{identifier}", headers=headers).raise_for_status().json()
        status = client.get(f"{url}/status", headers=headers).raise_for_status().json()
        assert status["authoring_enabled"] is False
        assert status["installation"] == row["installation"] == detail["installation"] == {
            "distribution": "example-tools", "directory": "greeter", "delivery_generation": 2,
            "delivery_status": "pending", "revision_enabled": True,
        }
        assert "draft_id" not in repr((status, rows, detail)) and "/private/" not in repr((status, rows, detail))
        pair = {"candidate_revision_id": status["candidate_revision_id"], "expected_active_revision_id": status["active_revision_id"]}
        for method, suffix in (("GET", "status"), ("POST", "inspect"), ("POST", "apply")):
            denial = client.request(method, f"{url}/{suffix}", headers=actor_headers("members"), json=pair)
            assert denial.status_code in (401, 403)
        client.post(f"{url}/inspect", json=pair, headers=headers).raise_for_status()
        applied = client.post(f"{url}/apply", json=pair, headers=headers).raise_for_status()
        assert applied.json()["active_revision_id"] == status["candidate_revision_id"]
        current = client.get(f"{url}/status", headers=headers).raise_for_status().json()
        assert current["candidate_revision_id"] is None
        assert current["installation"]["delivery_status"] == "current"


def test_apply_requires_authoring_enabled(admin_client: tuple[TestClient, ApplySdkRevision]) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject

    denied = client.post(_endpoint(command), json=_body(command), headers=actor_headers("umbod-admins"))

    assert denied.status_code == 409
    assert denied.json() == {"detail": {"code": "sdk_drafts_disabled"}}


@pytest.mark.parametrize("body", [
    {"candidate_revision_id": "not-a-uuid", "expected_active_revision_id": "not-a-uuid"},
    {"candidate_revision_id": str(uuid4()), "expected_active_revision_id": str(uuid4()), "source": "not returned"},
    [],
])
def test_apply_rejects_malformed_body(
    validation_admin_client: tuple[TestClient, ApplySdkRevision], body: object,
) -> None:
    client, command = validation_admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    set_sdk_authoring(client, True, headers)

    denied = client.post(_endpoint(command), json=body, headers=headers)

    assert denied.status_code == 422
    assert denied.json() == {"detail": {"code": "invalid_sdk_request"}}


@pytest.mark.parametrize("requirement,metadata,credentials", [
    ("unspecified", {"authentication_type": "bearer"}, {"bearer_token": "private-token"}),
    ("oauth2", {"authentication_type": "oauth2", "token_endpoint": "https://auth.example/token", "scopes": ["issues:read"]},
     {"client_id": "private-client", "client_secret": "private-token"}),
])
def test_inspect_then_apply_configures_new_http_target_without_returning_credentials(
    local_admin_client: tuple[TestClient, ApplySdkRevision], revision_runtime: RevisionTestRuntime,
    requirement: str, metadata: dict[str, object], credentials: dict[str, str],
) -> None:
    client, command = local_admin_client
    candidate = revision_runtime.manifests[CANDIDATE_SOURCE]
    scopes = metadata.get("scopes", [])
    declaration = {"description": "Find issues", "authentication": requirement, "scopes": scopes}
    revision_runtime.manifests[CANDIDATE_SOURCE] = candidate.model_copy(update={
        "http_targets": {"issues": "Find issues" if requirement == "unspecified" else declaration},
    })
    set_sdk_authoring(client, True, {})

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
    form = client.get(f"/api/admin/connectors/sdk/{command.connector_id}/configuration").raise_for_status()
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
    validation_local_admin_client: tuple[TestClient, ApplySdkRevision], operation: str,
    fields: dict[str, object], caplog: pytest.LogCaptureFixture,
) -> None:
    client, command = validation_local_admin_client
    set_sdk_authoring(client, True, {})

    response = client.post(f"{_revision_endpoint(command)}/{operation}", json={**_body(command), **fields})

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_sdk_request"}}
    assert "private-token" not in caplog.text


def test_apply_accepts_all_target_token_slots(local_admin_client: tuple[TestClient, ApplySdkRevision]) -> None:
    client, command = local_admin_client
    token = "x" * 4096
    slots = {f"slot_{i}": token for i in range(16)}
    targets = {
        f"target_{i}": {"origin": "https://issues.example", "authentication_type": "header_token", "header_tokens": slots}
        for i in range(16)
    }
    received: list[ApplySdkRevision] = []

    class RecordingApplication:
        async def apply(self, author: AdministratorDraftAuthor, command: ApplySdkRevision) -> AppliedSdkRevision:
            received.append(command)
            return AppliedSdkRevision(command.connector_id, command.expected_active_revision_id, command.candidate_revision_id)

    _admin_app(client).dependency_overrides[get_sdk_revision_application] = RecordingApplication
    applied = client.post(_endpoint(command), json={**_body(command), "review_id": "b" * 64, "http_authentication": targets})

    assert applied.status_code == 200
    assert token not in applied.text
    assert received[0].review_id == "b" * 64
    assert received[0].http_authentication.keys() == targets.keys()
    for authentication in received[0].http_authentication.values():
        assert isinstance(authentication, HeaderTokenSdkHttp)
        assert {name: value.get_secret_value() for name, value in authentication.header_tokens.items()} == slots


def test_apply_success_and_stale_retry_use_sanitized_contract(admin_client: tuple[TestClient, ApplySdkRevision]) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    set_sdk_authoring(client, True, headers)
    missing = client.post(_endpoint(command), json={**_body(command), "candidate_revision_id": str(uuid4())}, headers=headers)
    assert missing.status_code == 404
    assert missing.json() == {"detail": {"code": "sdk_candidate_not_found"}}

    applied = client.post(_endpoint(command), json=_body(command), headers=headers)

    assert applied.status_code == 200
    assert applied.json() == {
        "connector_id": str(command.connector_id),
        "previous_active_revision_id": str(command.expected_active_revision_id),
        "active_revision_id": str(command.candidate_revision_id),
    }
    set_sdk_authoring(client, False, headers)
    current = client.get(_revision_endpoint(command), headers=headers)
    assert current.status_code == 200
    assert current.json() == {"active_revision_id": str(command.candidate_revision_id)}
    set_sdk_authoring(client, True, headers)
    retry = client.post(_endpoint(command), json=_body(command), headers=headers)
    assert retry.status_code == 409
    assert retry.json() == {"detail": {"code": "sdk_active_revision_changed"}}
    assert client.post(f"/api/admin/connectors/sdk/{command.connector_id}/unpublish", headers=headers).status_code == 200
    unpublished = client.get(_revision_endpoint(command), headers=headers)
    assert unpublished.status_code == 200
    assert unpublished.json() == {"active_revision_id": str(command.candidate_revision_id)}


def test_status_uses_metadata_even_when_validator_cannot_open(
    admin_client: tuple[TestClient, ApplySdkRevision], monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    endpoint = f"{_revision_endpoint(command)}/status"

    async def unavailable_validator(self: AdminSdkRuntime) -> BoundedDraftValidator:
        pytest.fail("status must not open the draft validator")

    monkeypatch.setattr(AdminSdkRuntime, "draft_validator", unavailable_validator)
    expected = {
        "active_revision_id": str(command.expected_active_revision_id),
        "candidate_revision_id": None,
        "published": True,
        "authoring_enabled": False,
    }
    disabled = client.get(endpoint, headers=headers)
    assert disabled.status_code == 200
    assert disabled.json() == expected

    set_sdk_authoring(client, True, headers)
    enabled = client.get(endpoint, headers=headers)
    assert enabled.status_code == 200
    assert enabled.headers["Cache-Control"] == "no-store"
    assert enabled.json() == {**expected, "candidate_revision_id": str(command.candidate_revision_id), "authoring_enabled": True}

    assert client.post(f"/api/admin/connectors/sdk/{command.connector_id}/unpublish", headers=headers).status_code == 200
    unpublished = client.get(endpoint, headers=headers)
    assert unpublished.status_code == 200
    assert unpublished.json() == {**expected, "published": False, "authoring_enabled": True}


@pytest.mark.parametrize("action", ["status", "inspect", "apply"])
def test_revision_operations_do_not_report_storage_failure_as_authoring_disabled(
    admin_client: tuple[TestClient, ApplySdkRevision], monkeypatch: pytest.MonkeyPatch, action: str,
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
    assert response.json() == {"detail": {"code": "sdk_revision_apply_unavailable"}}
    assert client.get(_revision_endpoint(command), headers=headers).json() == {
        "active_revision_id": str(command.expected_active_revision_id),
    }


@pytest.mark.parametrize("action", ["inspect", "apply"])
@pytest.mark.parametrize("failure_type", [OSError, MontyError, RuntimeError])
def test_revision_validator_startup_failure_leaves_active_revision_unchanged(
    admin_client: tuple[TestClient, ApplySdkRevision], monkeypatch: pytest.MonkeyPatch,
    action: str, failure_type: type[Exception],
) -> None:
    client, command = admin_client
    overrides = _admin_app(client).dependency_overrides
    overrides[get_caller_context] = _verified_subject
    captured: list[ApplicationFailure] = []
    overrides[get_sdk_application_failures]().connect("test.sdk.startup", captured.append)
    headers = actor_headers("umbod-admins")
    set_sdk_authoring(client, True, headers)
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

    async def open_failing_validator(_runtime: AdminSdkRuntime) -> BoundedDraftValidator:
        async with sdk_connectors.open_sdk_draft_validator(max_processes=1, deadline_seconds=8.0) as validator:
            return BoundedDraftValidator(validator)

    with monkeypatch.context() as patch:
        patch.setattr(sdk_connectors, "AsyncMonty", fail)
        patch.setattr(AdminSdkRuntime, "draft_validator", open_failing_validator)
        response = client.post(f"{_revision_endpoint(command)}/{action}", headers=headers, json=_body(command))

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "sdk_revision_apply_unavailable"}}
    assert [event.kind for event in captured] == [ApplicationFailureKind.SDK_DRAFT_VALIDATION_STARTUP]
    assert private_detail not in repr(captured)
    assert client.get(_revision_endpoint(command), headers=headers).json() == {
        "active_revision_id": str(command.expected_active_revision_id),
    }
    assert client.post(f"{_revision_endpoint(command)}/{action}", headers=headers, json=_body(command)).status_code == 200


@pytest.mark.parametrize("action", ["inspect", "apply"])
@pytest.mark.parametrize("failure_type", [ValueError, RuntimeError])
def test_revision_dependency_does_not_translate_unexpected_validator_defect(
    admin_client: tuple[TestClient, ApplySdkRevision], monkeypatch: pytest.MonkeyPatch,
    action: str, failure_type: type[Exception],
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    set_sdk_authoring(client, True, headers)
    failure = failure_type("unexpected validator construction defect")

    async def fail(_runtime: AdminSdkRuntime) -> BoundedDraftValidator:
        raise failure

    monkeypatch.setattr(AdminSdkRuntime, "draft_validator", fail)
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

    monkeypatch.setattr(sdk_connectors, 'AsyncMonty', cancelled_pool)
    with pytest.raises(CancelledError) as raised:
        async with sdk_connectors.open_sdk_draft_validator(max_processes=1, deadline_seconds=8.0):
            pytest.fail('cancelled pool must not open')
    assert raised.value is cancellation


class FailingReadiness:
    def __init__(self, failure: BaseException) -> None:
        self._failure = failure

    async def ensure_ready(self) -> None:
        raise self._failure


def _authoring_with_failed_readiness(failure: BaseException) -> SdkRevisionAuthoring:
    return SdkRevisionAuthoring(AuthorizedSettings(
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


def test_inspect_returns_upload_probe_and_read_contract_changes(
    local_admin_client: tuple[TestClient, ApplySdkRevision], revision_runtime: RevisionTestRuntime,
) -> None:
    client, command = local_admin_client
    mixed = mixed_revision(revision_runtime.manifests[CANDIDATE_SOURCE])
    greet, disabled, upload = mixed.tools
    revised = disabled.model_copy(update={"upload": upload.upload, "input_schema": upload.input_schema})
    revision_runtime.manifests[CANDIDATE_SOURCE] = mixed.model_copy(update={
        "tools": (greet, revised), "connection_test": "ping",
        "http_targets": {"service": "Check availability"},
        "http_operations": {"ping": {"target": "service", "method": "GET", "path": ["ping"]}},
    })
    set_sdk_authoring(client, True, {})

    response = client.post(f"{_revision_endpoint(command)}/inspect", json=_body(command))

    assert response.status_code == 200
    comparison = response.json()
    assert comparison["prompts"]["added"] == [item.model_dump() for item in mixed.prompts]
    assert comparison["resources"]["added"] == [item.model_dump() for item in mixed.resources]
    assert comparison["connection_test"] == {"before": "", "after": "ping"}
    assert comparison["tools"]["changed"][0] == {
        "operation_name": "disabled", "fields": [
            {"field": "input_schema", "before": disabled.input_schema, "after": upload.input_schema},
            {"field": "upload", "before": "", "after": "document"},
        ],
    }
    assert comparison["runtime_checks"] == "not_run"
    assert revision_runtime.prepared == []


def test_inspect_returns_only_reviewed_pair_and_allowlisted_changes(
    admin_client: tuple[TestClient, ApplySdkRevision],
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    endpoint = f"{_revision_endpoint(command)}/inspect"
    set_sdk_authoring(client, True, headers)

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
        "prompts": {"added": [], "removed": [], "changed": []},
        "resources": {"added": [], "removed": [], "changed": []},
        "connection_test": {"before": "", "after": ""},
        "runtime_checks": "not_run",
    }


@pytest.mark.parametrize("case,status,code", [
    ("disabled", 409, "sdk_drafts_disabled"),
    ("unpublished", 409, "sdk_revision_apply_not_eligible"),
    ("stale", 409, "sdk_active_revision_changed"),
    ("same", 409, "sdk_candidate_already_active"),
    ("missing", 404, "sdk_candidate_not_found"),
    ("invalid", 422, "sdk_candidate_invalid"),
    ("unavailable", 503, "sdk_revision_apply_unavailable"),
])
def test_inspect_rejection_uses_sanitized_error_envelope(
    admin_client: tuple[TestClient, ApplySdkRevision], revision_runtime: RevisionTestRuntime,
    case: str, status: int, code: str,
) -> None:
    client, command = admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    if case != "disabled":
        set_sdk_authoring(client, True, headers)
    body = _body(command)
    match case:
        case "unpublished":
            assert client.post(f"/api/admin/connectors/sdk/{command.connector_id}/unpublish", headers=headers).status_code == 200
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
    validation_local_admin_client: tuple[TestClient, ApplySdkRevision], operation: str,
) -> None:
    client, command = validation_local_admin_client
    set_sdk_authoring(client, True, {})
    content = json.dumps(_body(command)).ljust(1025)

    response = client.post(f"{_revision_endpoint(command)}/{operation}", content=content)

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_sdk_request"}}


@pytest.mark.parametrize("content", [
    '{"candidate_revision_id":"invalid"}',
    '{"candidate_revision_id":1,"candidate_revision_id":2}',
])
def test_inspect_rejects_malformed_body(
    validation_admin_client: tuple[TestClient, ApplySdkRevision], content: str,
) -> None:
    client, command = validation_admin_client
    _admin_app(client).dependency_overrides[get_caller_context] = _verified_subject
    headers = actor_headers("umbod-admins")
    set_sdk_authoring(client, True, headers)

    response = client.post(f"{_revision_endpoint(command)}/inspect", content=content, headers=headers)

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_sdk_request"}}
