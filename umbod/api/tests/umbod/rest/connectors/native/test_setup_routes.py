from collections.abc import Iterator
from pathlib import Path
from time import monotonic_ns
from typing import Literal
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.access_logging import MemoryAccessLogSink
from umbod.core.access_logging import AccessLogTransformation
from umbod.core.access_logging.adapters.asgi import AccessLogMiddleware
from umbod.core.access_logging.adapters.routing import RegisteredRouteTemplates
from umbod.core.configuration.persistence import TextCipher
from umbod.core.connectors.native.setup import NativeField, NativeFreshCredentialsRequired, NativeReady, NativeReview
from umbod.core.connectors.portable.setup import NeedsAttention
from umbod.core.connectors.setup import SetupFailure, utc_now
from umbod.rest.connectors.native.dependencies import get_native_setup_service
from umbod.rest.connectors.proposals import get_proposal_kind
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_ORIGIN = "http://127.0.0.1:24911"
_HEADERS = {"Origin": _ORIGIN, "X-Umbod-Web-Request": "1"}
_ID = uuid4()
_PATH = f"/api/admin/connector-proposals/{_ID}"
_SECRET = "native-secret-not-for-display"
_EXPIRES = utc_now()


class SetupService:
    def __init__(self) -> None:
        self.review: NativeReview | SetupFailure = NativeReview(
            _ID, _EXPIRES, "inventory", "Inventory",
            (
                NativeField(name="port", type="integer", required=True, secret=False),
                NativeField(name="token", type="string", required=True, secret=True),
            ),
            {"port": "443", "token": _SECRET, "unknown": _SECRET}, True,
        )
        self.approval: NativeReady | NativeFreshCredentialsRequired = NativeReady(_ID, _EXPIRES, "inventory")
        self.calls: list[tuple[str, UUID]] = []
        self.submissions: list[dict[str, str]] = []
        self.ciphers: list[TextCipher] = []

    async def browser_review(self, setup_id: UUID, cipher: TextCipher) -> NativeReview | SetupFailure:
        self.calls.append(("review", setup_id))
        self.ciphers.append(cipher)
        return self.review

    async def approve(
        self, setup_id: UUID, settings: dict[str, str], cipher: TextCipher,
    ) -> NativeReady | NativeFreshCredentialsRequired:
        self.calls.append(("approve", setup_id))
        self.ciphers.append(cipher)
        self.submissions.append(settings)
        return self.approval

    async def cancel(self, setup_id: UUID) -> NeedsAttention:
        self.calls.append(("cancel", setup_id))
        return NeedsAttention(setup_id, _EXPIRES, "cancelled")


@pytest.fixture
def factories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> ConnectorApiDependencyFactories:
    deployment = tmp_path / "availability.json"
    deployment.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    settings = APISettings(
        runtime={"profile": "local", "auth": "dev"},
        rest={"metrics_enabled": False},
        endpoints={"site_base_url": _ORIGIN},
        admin_authentication={
            "mode": "simulation", "environment": "development", "simulated_admin": getattr(request, "param", True),
            "simulated_user_id": "workspace-administrator",
        },
    )
    return ConnectorApiDependencyFactories.from_settings(settings, create_inmemory_runtime(), [])


@pytest.fixture
def app(factories: ConnectorApiDependencyFactories) -> FastAPI:
    return create_app_with_dependency_factories(factories)


@pytest.fixture
def logs() -> MemoryAccessLogSink:
    return MemoryAccessLogSink()


@pytest.fixture
def service() -> SetupService:
    return SetupService()


@pytest.fixture
def workspace(app: FastAPI, service: SetupService, logs: MemoryAccessLogSink) -> Iterator[TestClient]:
    admin = next(route.app for route in app.routes if isinstance(route, Mount) and route.path == "/api/admin")

    def proposal_kind() -> Literal["native"]:
        return "native"

    def get_test_service() -> SetupService:
        return service

    def logging_failure() -> None:
        pytest.fail("Access logging failed")

    admin.dependency_overrides[get_proposal_kind] = proposal_kind
    admin.dependency_overrides[get_native_setup_service] = get_test_service
    logged = AccessLogMiddleware(
        app, AccessLogTransformation(logs), RegisteredRouteTemplates(app.routes), monotonic_ns, logging_failure,
    )
    with TestClient(logged, base_url=_ORIGIN, follow_redirects=False) as client:
        yield client


@pytest.mark.parametrize("method,suffix", [("GET", ""), ("POST", "/approve"), ("POST", "/cancel")])
def test_native_setup_routes_are_retired(workspace: TestClient, method: str, suffix: str) -> None:
    response = workspace.request(method, f"/api/admin/connectors/native/setup/{_ID}{suffix}", headers=_HEADERS)

    assert response.status_code == 404


@pytest.mark.parametrize("method,suffix", [("GET", ""), ("POST", "/approve"), ("POST", "/cancel")])
def test_unknown_proposal_is_hidden_before_body_validation(app: FastAPI, method: str, suffix: str) -> None:
    with TestClient(app, base_url=_ORIGIN) as client:
        response = client.request(
            method, f"{_PATH}{suffix}", content=_SECRET if method == "POST" else None,
            headers={**_HEADERS, "Content-Type": "application/json"},
        )

    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "http_setup_not_found"}}
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"


def test_review_only_prefills_declared_public_settings(
    workspace: TestClient, service: SetupService, factories: ConnectorApiDependencyFactories,
) -> None:
    response = workspace.get(_PATH)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.json() == {
        "status": "waiting_for_user", "setup_id": str(_ID), "expires_at": _EXPIRES.isoformat().replace("+00:00", "Z"),
        "connector_id": "inventory", "connector_name": "Inventory", "configuration_saved": True,
        "fields": [
            {"name": "port", "type": "integer", "required": True, "secret": False},
            {"name": "token", "type": "string", "required": True, "secret": True},
        ],
        "settings": {"port": "443"},
    }
    assert service.calls == [("review", _ID)]
    assert service.ciphers == [factories.connector_ciphers.configuration]


@pytest.mark.parametrize("settings", [{"port": "443"}, {"port": "444", "token": _SECRET}])
def test_approval_forwards_only_supplied_settings_without_logging_credentials(
    workspace: TestClient, service: SetupService, logs: MemoryAccessLogSink, factories: ConnectorApiDependencyFactories,
    settings: dict[str, str],
) -> None:
    response = workspace.post(f"{_PATH}/approve", json={"settings": settings}, headers=_HEADERS)

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "connector_id": "inventory"}
    assert response.headers["Cache-Control"] == "no-store"
    assert service.calls == [("approve", _ID)]
    assert service.submissions == [settings]
    assert service.ciphers == [factories.connector_ciphers.configuration]
    record, = logs.records
    assert _SECRET not in repr(record)
    assert str(_ID) not in repr(record)


def test_approval_requests_fresh_credentials_without_echoing_input(workspace: TestClient, service: SetupService) -> None:
    service.approval = NativeFreshCredentialsRequired()

    response = workspace.post(f"{_PATH}/approve", json={"settings": {"token": _SECRET}}, headers=_HEADERS)

    assert response.status_code == 422
    assert response.json() == {"detail": "fresh_credentials_required"}
    assert response.headers["Cache-Control"] == "no-store"


def test_cancel_returns_only_terminal_status(workspace: TestClient, service: SetupService) -> None:
    response = workspace.post(f"{_PATH}/cancel", headers=_HEADERS)

    assert response.status_code == 200
    assert response.json() == {"status": "needs_attention", "reason": "cancelled"}
    assert service.calls == [("cancel", _ID)]


@pytest.mark.parametrize("suffix,body", [
    ("approve", '{"settings":{"token":"native-secret-not-for-display"}'),
    ("approve", '{"settings":{"token":"native-secret-not-for-display","token":""}}'),
    ("approve", '{"settings":{"native-secret-not-for-display":42}}'),
    ("approve", r'{"settings":{"token":"native-secret-not-for-display\ud800"}}'),
    ("approve", '{"settings":{},"extra":"native-secret-not-for-display"}'),
    pytest.param("approve", '{"settings":{}}' + ' ' * 131072, id="oversized"),
    ("cancel", '{"token":"native-secret-not-for-display"}'),
])
def test_invalid_input_is_private_and_never_reaches_service(
    workspace: TestClient, service: SetupService, logs: MemoryAccessLogSink, suffix: str, body: str,
) -> None:
    response = workspace.post(f"{_PATH}/{suffix}", content=body, headers={**_HEADERS, "Content-Type": "application/json"})

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert _SECRET not in response.text
    assert _SECRET not in repr(logs.records)
    assert not service.calls


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://foreign.example"}, {**_HEADERS, "Sec-Fetch-Site": "cross-site"}])
def test_approval_requires_workspace_origin(workspace: TestClient, service: SetupService, headers: dict[str, str]) -> None:
    response = workspace.post(f"{_PATH}/approve", headers=headers, json={"settings": {"token": _SECRET}})

    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "no-store"
    assert not service.calls


@pytest.mark.parametrize("factories", [False], indirect=True)
def test_non_administrator_cannot_review(workspace: TestClient, service: SetupService) -> None:
    response = workspace.get(_PATH)

    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "no-store"
    assert not service.calls


@pytest.mark.parametrize("failure,status", [
    (SetupFailure("configuration_failed"), 422), (SetupFailure("ineligible"), 404),
    (SetupFailure("unavailable"), 503), (SetupFailure("write_unconfirmed"), 503),
])
def test_setup_failures_are_private(workspace: TestClient, service: SetupService, failure: SetupFailure, status: int) -> None:
    service.review = failure

    response = workspace.get(_PATH)

    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
