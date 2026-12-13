from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic_ns
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.access_logging import MemoryAccessLogSink
from umbod.core.access_logging import AccessLogTransformation
from umbod.core.access_logging.adapters.asgi import AccessLogMiddleware
from umbod.core.access_logging.adapters.routing import RegisteredRouteTemplates
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, LOCAL_DEVELOPMENT_ISSUER, SubjectIdentity
from umbod.core.connectors.portable.managed.http_authentication import BearerPortableHttp, PortableHttpAuthentication, UnauthenticatedPortableHttp
from umbod.core.connectors.portable.setup import NeedsAttention, Ready, SetupFailure, SetupResult, WaitingForUser, utc_now
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.connectors.portable.setup_dependencies import get_http_setup_service
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_ORIGIN = "http://127.0.0.1:24911"
_HEADERS = {"Origin": _ORIGIN, "X-Umbod-Web-Request": "1"}
_SETUP_ID = uuid4()
_CONNECTOR_ID = uuid4()
_PATH = f"/api/admin/connectors/portable/http-setup/{_SETUP_ID}"
_SECRET = "unique-token-dont-echo"
_NOT_FOUND = {"detail": {"code": "http_setup_not_found"}}


class SetupService:
    def __init__(self) -> None:
        self.result: SetupResult = WaitingForUser(
            setup_id=_SETUP_ID,
            expires_at=utc_now(),
            connector_id=_CONNECTOR_ID,
            needs_configuration=True, configuration_fields=(), configuration={},
            connector_name="Listings",
            active_revision_id=uuid4(),
            target_id="listings",
            description="List homes",
            origin="https://old.example",
            authentication_type="bearer",
        )
        self.calls: list[tuple[str, UUID]] = []
        self.approvals: list[PortableHttpAuthentication] = []

    async def status_by_id(self, setup_id: UUID) -> SetupResult:
        self.calls.append(("status", setup_id))
        return self.result

    async def approve(
        self, setup_id: UUID, authentication: PortableHttpAuthentication, configuration: dict[str, str],
        check_runtime: Callable[[UUID, dict[str, str]], Awaitable[bool]],
    ) -> SetupResult:
        self.calls.append(("approve", setup_id))
        self.approvals.append(authentication)
        return Ready(setup_id, utc_now(), _CONNECTOR_ID)

    async def cancel(self, setup_id: UUID) -> SetupResult:
        self.calls.append(("cancel", setup_id))
        return NeedsAttention(setup_id, utc_now(), "cancelled")


def _settings(*, packaged: bool, administrator: bool) -> APISettings:
    return APISettings(
        runtime={"profile": "local", "auth": "dev"},
        rest={"metrics_enabled": False},
        mcp={"packaged_local_mode": packaged},
        endpoints={"site_base_url": _ORIGIN},
        admin_authentication={
            "mode": "simulation", "environment": "development", "simulated_admin": administrator,
            "simulated_user_id": "workspace-administrator",
        },
    )


@contextmanager
def _workspace(
    settings: APISettings, service: SetupService, logs: MemoryAccessLogSink,
    *, caller: CallerContext | None,
) -> Iterator[TestClient]:
    factories = ConnectorApiDependencyFactories.from_settings(settings, create_inmemory_runtime(), [])
    app = create_app_with_dependency_factories(factories)
    admin = next(route.app for route in app.routes if isinstance(route, Mount) and route.path == "/api/admin")

    def get_test_service() -> SetupService:
        return service

    def get_test_caller() -> CallerContext | None:
        return caller

    def inaccessible_access_observation() -> None:
        pytest.fail("Access logging failed")

    admin.dependency_overrides[get_http_setup_service] = get_test_service
    if caller is not None:
        admin.dependency_overrides[get_caller_context] = get_test_caller
    logged_app = AccessLogMiddleware(
        app, AccessLogTransformation(logs), RegisteredRouteTemplates(app.routes), monotonic_ns,
        inaccessible_access_observation,
    )
    with TestClient(logged_app, base_url=_ORIGIN, follow_redirects=False) as client:
        yield client


@pytest.fixture
def service() -> SetupService:
    return SetupService()


@pytest.fixture
def logs() -> MemoryAccessLogSink:
    return MemoryAccessLogSink()


@pytest.fixture
def empty_availability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    deployment = tmp_path / "availability.json"
    deployment.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))


@pytest.fixture(params=[True, False], ids=["packaged", "development"])
def workspace(
    service: SetupService, logs: MemoryAccessLogSink, empty_availability: None, request: pytest.FixtureRequest,
) -> Iterator[TestClient]:
    with _workspace(_settings(packaged=request.param, administrator=True), service, logs, caller=None) as client:
        enabled = client.patch("/api/admin/system-settings/portable-connectors", json={"enabled": True}, headers=_HEADERS)
        assert enabled.status_code == 200
        logs.records.clear()
        yield client


def test_setup_get_returns_only_pending_review_fields(workspace: TestClient, service: SetupService) -> None:
    pending = service.result
    assert isinstance(pending, WaitingForUser)

    response = workspace.get(_PATH)

    assert response.status_code == 200
    assert response.json() == {
        "status": "waiting_for_user",
        "connector_id": str(pending.connector_id),
        "connector_name": "Listings",
        "configuration_fields": [], "configuration": {},
        "active_revision_id": str(pending.active_revision_id),
        "target_id": "listings",
        "description": "List homes",
        "origin": "https://old.example",
        "authentication_type": "bearer",
        "expires_at": pending.expires_at.isoformat().replace("+00:00", "Z"),
    }
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert service.calls == [("status", _SETUP_ID)]


@pytest.mark.parametrize("authentication_type", ["none", "bearer"])
def test_setup_approval_passes_only_canonical_authentication_to_service(
    workspace: TestClient, service: SetupService, authentication_type: str,
) -> None:
    body = {"origin": "HTTPS://New.Example/", "authentication_type": authentication_type}
    if authentication_type == "bearer":
        body["bearer_token"] = _SECRET

    response = workspace.post(f"{_PATH}/approve", json=body, headers=_HEADERS)

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "connector_id": str(_CONNECTOR_ID)}
    assert service.calls == [("approve", _SETUP_ID)]
    authentication, = service.approvals
    assert authentication.origin == "https://new.example"
    if authentication_type == "bearer":
        assert isinstance(authentication, BearerPortableHttp)
        assert authentication.bearer_token.get_secret_value() == _SECRET
    else:
        assert isinstance(authentication, UnauthenticatedPortableHttp)


def test_setup_cancel_requires_no_body_and_returns_terminal_reason(
    workspace: TestClient, service: SetupService,
) -> None:
    response = workspace.post(f"{_PATH}/cancel", headers=_HEADERS)

    assert response.status_code == 200
    assert response.json() == {"status": "needs_attention", "reason": "cancelled"}
    assert service.calls == [("cancel", _SETUP_ID)]


@pytest.mark.parametrize("suffix,body", [
    ("/approve", b'{"authentication_type":"bearer","bearer_token":"unique-token-dont-echo","origin":"https://bad.example/private"}'),
    ("/approve", b'{"authentication_type":"none","bearer_token":"unique-token-dont-echo","origin":"https://api.example"}'),
    ("/approve", b'{"authentication_type":"unique-token-dont-echo"}'),
    ("/approve", b'{"authentication_type":"none","unique-token-dont-echo":"extra-field"}'),
    ("/approve", b'{"authentication_type":"none","authentication_type":"unique-token-dont-echo"}'),
    ("/approve", b'{"bearer_token":"unique-token-dont-echo"'),
    ("/cancel", b'{"bearer_token":"unique-token-dont-echo"}'),
])
def test_setup_invalid_bodies_never_reach_service_or_echo_data(
    workspace: TestClient, service: SetupService, logs: MemoryAccessLogSink, suffix: str, body: bytes,
) -> None:
    response = workspace.post(
        f"{_PATH}{suffix}", content=body, headers={**_HEADERS, "Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert _SECRET not in response.text
    assert service.calls == []
    record, = logs.records
    assert record.route_template == f"/api/admin/connectors/portable/http-setup/{{setup_id}}{suffix}"
    assert _SECRET not in repr(record)


@pytest.mark.parametrize("headers", [
    {"Origin": "http://127.0.0.1:24912"},
    {"Origin": _ORIGIN, "Sec-Fetch-Site": "cross-site"},
    {"Origin": _ORIGIN, "Authorization": "Bearer bundled-test-bearer"},
    {"Origin": _ORIGIN, "Authorization": "Bearer umbod_agent_v1_untrusted"},
    {},
])
def test_setup_post_denies_foreign_missing_origin_or_explicit_credentials(
    workspace: TestClient, service: SetupService, headers: dict[str, str],
) -> None:
    response = workspace.post(f"{_PATH}/cancel", headers=headers)

    assert response.status_code == 404
    assert response.json() == _NOT_FOUND
    assert service.calls == []


@pytest.mark.parametrize("method,suffix", [("GET", ""), ("POST", "/approve"), ("POST", "/cancel")])
def test_setup_rechecks_authoring_switch(
    workspace: TestClient, service: SetupService, method: str, suffix: str,
) -> None:
    disabled = workspace.patch("/api/admin/system-settings/portable-connectors", json={"enabled": False}, headers=_HEADERS)
    assert disabled.status_code == 200

    response = workspace.request(method, f"{_PATH}{suffix}", headers=_HEADERS)

    assert response.status_code == 404
    assert response.json() == _NOT_FOUND
    assert service.calls == []


@pytest.mark.parametrize("packaged,administrator,subject", [
    (False, False, None),
    (True, False, None),
    (True, True, "different-local-subject"),
])
def test_setup_denies_non_administrator_or_mismatched_simulation_identity(
    service: SetupService, logs: MemoryAccessLogSink, packaged: bool, administrator: bool, subject: str | None,
    empty_availability: None,
) -> None:
    caller = CallerContext(
        authentication=AuthenticationProvenance.LOCAL_SIMULATION,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value=LOCAL_DEVELOPMENT_ISSUER), subject=subject),
    ) if subject is not None else None
    with _workspace(_settings(packaged=packaged, administrator=administrator), service, logs, caller=caller) as client:
        response = client.get(_PATH)

    assert response.status_code == 404
    assert response.json() == _NOT_FOUND
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert service.calls == []


def test_setup_never_redirects_or_echoes_unaccepted_query(workspace: TestClient, service: SetupService) -> None:
    response = workspace.get(f"{_PATH}/?unexpected={_SECRET}")

    assert response.status_code == 404
    assert "location" not in response.headers
    assert _SECRET not in response.text
    assert service.calls == []


@pytest.mark.parametrize("failure,status", [
    (SetupFailure("not_found"), 404),
    (SetupFailure("ineligible"), 404),
    (SetupFailure("configuration_failed"), 422),
    (SetupFailure("unavailable"), 503),
    (SetupFailure("write_unconfirmed"), 503),
])
def test_setup_maps_service_failure_to_safe_http_result(
    workspace: TestClient, service: SetupService, failure: SetupFailure, status: int,
) -> None:
    service.result = failure

    response = workspace.get(_PATH)

    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
