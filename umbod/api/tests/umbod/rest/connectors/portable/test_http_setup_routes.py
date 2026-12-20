from asyncio import to_thread
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import monotonic_ns
from typing import Literal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from umbod_sdk.connectors.api.targets import TargetRef
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.access_logging import MemoryAccessLogSink
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from tests.support.portable_admin_applications import portable_admin_application, set_portable_authoring
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.access_logging import AccessLogTransformation
from umbod.core.access_logging.adapters.asgi import AccessLogMiddleware
from umbod.core.access_logging.adapters.routing import RegisteredRouteTemplates
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, LOCAL_DEVELOPMENT_ISSUER, SubjectIdentity
from umbod.core.connectors.portable.managed.configuration import SettingsCheck
from umbod.core.connectors.portable.managed.administration import ManagedPortableAdministration, PortableRuntimeConflict, PortableRuntimeUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.http_authentication import BearerPortableHttp, HeaderTokenPortableHttp, OAuth2PortableHttp, PortableHttpAuthentication, UnauthenticatedPortableHttp
from umbod.core.connectors.portable.setup import NeedsAttention, Ready, SetupFailure, SetupResult, WaitingForUser, utc_now
from umbod.core.connectors.portable.setup.models import HttpTargetReview
from umbod.core.system_settings import UpdatePortableConnectorSettings, create_system_settings_service_with_defaults
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.connectors.portable.setup_dependencies import get_portable_setup_service
from umbod.rest.connectors.portable.setup_routes import router as setup_router
from umbod.rest.connectors.proposals import get_proposal_kind, router as proposals_router
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.system_settings.routes import router as settings_router
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_ORIGIN = "http://127.0.0.1:24911"
_HEADERS = {"Origin": _ORIGIN, "X-Umbod-Web-Request": "1"}
_SETUP_ID = uuid4()
_CONNECTOR_ID = uuid4()
_REVISION_ID = uuid4()
_PUBLICATION = {"connector_id": str(_CONNECTOR_ID), "active_revision_id": str(_REVISION_ID)}
_PROPOSAL_TEMPLATE = "/api/admin/connector-proposals/{setup_id}"
_PUBLISH_TEMPLATE = "/api/admin/connectors/portable/setup/{setup_id}/publish"
_PATH = _PROPOSAL_TEMPLATE.format(setup_id=_SETUP_ID)
_PUBLISH_PATH = _PUBLISH_TEMPLATE.format(setup_id=_SETUP_ID)
_SECRET = "unique-token-dont-echo"
_NOT_FOUND = {"detail": {"code": "connector_setup_not_found"}}


class SetupService:
    def __init__(self) -> None:
        self.result: SetupResult = WaitingForUser(
            setup_id=_SETUP_ID,
            expires_at=utc_now(),
            connector_id=_CONNECTOR_ID,
            needs_configuration=True, configuration_fields=(), configuration={},
            connector_name="Listings",
            active_revision_id=uuid4(),
            targets=(
                HttpTargetReview(
                    target_id="listings", description="List homes", origin="https://old.example",
                    authentication_type="bearer", action="replace",
                ),
                HttpTargetReview(
                    target_id="maps", description="Show maps", origin="https://maps.example",
                    authentication_type="none", action="configure",
                ),
            ),
        )
        self.calls: list[tuple[str, UUID]] = []
        self.approvals: list[tuple[dict[str, PortableHttpAuthentication], dict[str, str]]] = []

    async def status_by_id(self, setup_id: UUID) -> SetupResult:
        self.calls.append(("status", setup_id))
        return self.result

    async def approve(
        self, setup_id: UUID, authentications: dict[TargetRef, PortableHttpAuthentication], configuration: dict[str, str],
        check_runtime: SettingsCheck,
    ) -> SetupResult:
        self.calls.append(("approve", setup_id))
        self.approvals.append(({ref.target_id: value for ref, value in authentications.items()}, configuration))
        return Ready(setup_id, utc_now(), _CONNECTOR_ID, _REVISION_ID)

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


def proposal_kind() -> Literal["portable"]:
    return "portable"


def _application(
    factories: ConnectorApiDependencyFactories, service: SetupService, *, caller: CallerContext | None,
) -> FastAPI:
    app = create_app_with_dependency_factories(factories)
    admin = next(route.app for route in app.routes if isinstance(route, Mount) and route.path == "/api/admin")

    def get_test_service() -> SetupService:
        return service

    def get_test_caller() -> CallerContext | None:
        return caller

    admin.dependency_overrides[get_proposal_kind] = proposal_kind
    admin.dependency_overrides[get_portable_setup_service] = get_test_service
    if caller is not None:
        admin.dependency_overrides[get_caller_context] = get_test_caller
    return app


@pytest.fixture
def service() -> SetupService:
    return SetupService()


@pytest.fixture
def logs() -> MemoryAccessLogSink:
    return MemoryAccessLogSink()


@pytest.fixture(autouse=True)
def empty_availability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    deployment = tmp_path / "availability.json"
    deployment.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))


@pytest.fixture(params=[True, False], ids=["packaged", "development"])
def workspace_app(service: SetupService, request: pytest.FixtureRequest) -> FastAPI:
    settings = _settings(packaged=request.param, administrator=True)
    factories = ConnectorApiDependencyFactories.from_settings(settings, create_inmemory_runtime(), [])
    return _application(factories, service, caller=None)


@contextmanager
def _enabled_client(app: FastAPI | AccessLogMiddleware) -> Iterator[TestClient]:
    with TestClient(app, base_url=_ORIGIN, follow_redirects=False) as client:
        set_portable_authoring(client, True, _HEADERS)
        yield client


@pytest.fixture
def workspace(workspace_app: FastAPI) -> Iterator[TestClient]:
    with _enabled_client(workspace_app) as client:
        yield client


@pytest.fixture(scope="module")
def setup_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(
        proposals_router, setup_router, settings_router, reuse_routes=reuse_admin_routes,
    )


def _setup_application(routes: FastApiTestApplicationFactory, service: SetupService, *, packaged: bool) -> FastAPI:
    def setup_service() -> SetupService:
        return service

    admin = routes.create()
    admin.dependency_overrides[get_portable_setup_service] = setup_service
    admin.dependency_overrides[get_proposal_kind] = proposal_kind
    return portable_admin_application(admin, _settings(packaged=packaged, administrator=True))


@pytest.fixture(params=[True, False], ids=["packaged", "development"])
def validation_app(
    setup_routes: FastApiTestApplicationFactory, service: SetupService, request: pytest.FixtureRequest,
) -> FastAPI:
    return _setup_application(setup_routes, service, packaged=request.param)


@pytest.fixture
def validation_workspace(validation_app: FastAPI) -> Iterator[TestClient]:
    with _enabled_client(validation_app) as client:
        yield client


@pytest.fixture
def logged_workspace(workspace_app: FastAPI, logs: MemoryAccessLogSink) -> Iterator[TestClient]:
    with _logged_client(workspace_app, logs) as client:
        yield client


@pytest.fixture
def invalid_body_workspace(validation_app: FastAPI, logs: MemoryAccessLogSink) -> Iterator[TestClient]:
    with _logged_client(validation_app, logs) as client:
        yield client


@contextmanager
def _logged_client(workspace_app: FastAPI, logs: MemoryAccessLogSink) -> Iterator[TestClient]:
    def inaccessible_access_observation() -> None:
        pytest.fail("Access logging failed")

    logged_app = AccessLogMiddleware(
        workspace_app, AccessLogTransformation(logs), RegisteredRouteTemplates(workspace_app.routes), monotonic_ns,
        inaccessible_access_observation,
    )
    with _enabled_client(logged_app) as client:
        yield client


@pytest.mark.parametrize("reuse", [False, True], ids=["fresh", "reused"])
def test_route_reuse_never_shares_application_state_or_overrides(reuse: bool) -> None:
    factory = FastApiTestApplicationFactory(setup_router, reuse_routes=reuse)
    first = factory.create()
    second = factory.create()
    first.state.service = SetupService()
    first.dependency_overrides[get_portable_setup_service] = lambda: first.state.service
    assert (first.routes[0] is second.routes[0]) is reuse
    assert first.routes is not second.routes
    assert get_portable_setup_service not in second.dependency_overrides
    assert not hasattr(second.state, "service")


@pytest.mark.parametrize("packaged", [True, False], ids=["packaged", "development"])
def test_reused_and_fresh_routes_match_for_status_and_private_rejection(packaged: bool) -> None:
    result = NeedsAttention(_SETUP_ID, utc_now(), "configuration_changed")
    responses = []
    for reuse in (False, True):
        routes = FastApiTestApplicationFactory(
            proposals_router, setup_router, settings_router, reuse_routes=reuse,
        )
        service = SetupService()
        service.result = result
        logs = MemoryAccessLogSink()
        with _logged_client(_setup_application(routes, service, packaged=packaged), logs) as client:
            _assert_private_rejection(client, service, logs, "/approve", b'{"bearer_token":"unique-token-dont-echo"')
            response = client.get(_PATH)
            assert response.status_code == 200
            assert service.calls == [("status", _SETUP_ID)]
            responses.append((response.json(), response.headers["Cache-Control"], response.headers["Referrer-Policy"]))
    assert responses[0] == responses[1]


def test_shared_routes_isolate_overlapping_clients_after_failure(setup_routes: FastApiTestApplicationFactory) -> None:
    first = SetupService()
    second = SetupService()
    first.result = NeedsAttention(_SETUP_ID, utc_now(), "configuration_changed")

    def abort_other_client(active: TestClient) -> None:
        with _enabled_client(_setup_application(setup_routes, second, packaged=False)) as other:
            assert other.get(_PATH).json()["status"] == "waiting_for_user"
            set_portable_authoring(other, False, _HEADERS)
            assert other.get(_PATH).status_code == 404
            assert active.get(_PATH).json()["status"] == "needs_attention"
            raise RuntimeError("abort second client")

    with _enabled_client(_setup_application(setup_routes, first, packaged=False)) as active:
        with pytest.raises(RuntimeError, match="abort second client"):
            abort_other_client(active)
        assert active.get(_PATH).json()["status"] == "needs_attention"
    assert first.calls == [("status", _SETUP_ID)] * 2
    assert second.calls == [("status", _SETUP_ID)]


def test_shared_routes_isolate_an_inflight_failure(setup_routes: FastApiTestApplicationFactory) -> None:
    entered = Event()
    release = Event()

    class FailingService(SetupService):
        async def status_by_id(self, setup_id: UUID) -> SetupResult:
            assert setup_id == _SETUP_ID
            entered.set()
            assert await to_thread(release.wait, 10)
            raise RuntimeError("in-flight failure")

    healthy = SetupService()
    first = _setup_application(setup_routes, FailingService(), packaged=True)
    second = _setup_application(setup_routes, healthy, packaged=False)
    with _enabled_client(first) as failing, _enabled_client(second) as active, ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(failing.get, _PATH)
        try:
            assert entered.wait(10)
            assert active.get(_PATH).json()["status"] == "waiting_for_user"
        finally:
            release.set()
        with pytest.raises(RuntimeError, match="in-flight failure"):
            pending.result(timeout=10)
        assert active.get(_PATH).json()["status"] == "waiting_for_user"
    assert healthy.calls == [("status", _SETUP_ID)] * 2


def test_shared_routes_require_an_active_lifespan(setup_routes: FastApiTestApplicationFactory) -> None:
    app = _setup_application(setup_routes, SetupService(), packaged=False)
    client = TestClient(app, base_url=_ORIGIN)
    try:
        with pytest.raises(RuntimeError, match="dependency factories are not wired"):
            client.get(_PATH)
    finally:
        client.close()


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
        "http_targets": [
            {
                "target_id": "listings", "description": "List homes", "token_headers": {}, "origin": "https://old.example",
                "authentication": "unspecified", "scopes": [], "authentication_type": "bearer", "action": "replace",
            },
            {
                "target_id": "maps", "description": "Show maps", "token_headers": {}, "origin": "https://maps.example",
                "authentication": "unspecified", "scopes": [], "authentication_type": "none", "action": "configure",
            },
        ],
        "expires_at": pending.expires_at.isoformat().replace("+00:00", "Z"),
    }
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert service.calls == [("status", _SETUP_ID)]


def test_setup_approval_passes_canonical_authentications_and_settings_together(
    logged_workspace: TestClient, service: SetupService, logs: MemoryAccessLogSink,
) -> None:
    body = {
        "configuration": {"region": "west"},
        "http_targets": {
            "listings": {"origin": "HTTPS://New.Example/", "authentication_type": "bearer", "bearer_token": _SECRET},
            "maps": {"origin": "HTTPS://Maps.Example/", "authentication_type": "none"},
        },
    }

    log_start = len(logs.records)
    response = logged_workspace.post(f"{_PATH}/approve", json=body, headers=_HEADERS)

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "connector_id": str(_CONNECTOR_ID)}
    assert service.calls == [("approve", _SETUP_ID)]
    (authentications, configuration), = service.approvals
    assert configuration == {"region": "west"}
    assert set(authentications) == {"listings", "maps"}
    listings = authentications["listings"]
    assert isinstance(listings, BearerPortableHttp)
    assert listings.origin == "https://new.example"
    assert listings.bearer_token.get_secret_value() == _SECRET
    assert authentications["maps"] == UnauthenticatedPortableHttp(origin="https://maps.example", authentication_type="none")
    record, = logs.records[log_start:]
    assert record.route_template == _PROPOSAL_TEMPLATE + "/approve"
    assert _SECRET not in repr(record)


def test_setup_exposes_declared_header_but_never_the_approved_token(
    logged_workspace: TestClient, service: SetupService, logs: MemoryAccessLogSink,
) -> None:
    assert isinstance(service.result, WaitingForUser)
    target = service.result.targets[0].model_copy(update={
        "token_headers": {"key": "X-API-Key", "account": "X-Account"}, "authentication_type": "header_token",
    })
    service.result = replace(service.result, targets=(target,))
    assert logged_workspace.get(_PATH).json()["http_targets"][0]["token_headers"] == target.token_headers
    body = {"origin": target.origin, "authentication_type": "header_token", "header_tokens": {"key": _SECRET, "account": "account-secret"}}
    response = logged_workspace.post(
        f"{_PATH}/approve", json={"configuration": {}, "http_targets": {"listings": body}}, headers=_HEADERS,
    )
    assert response.status_code == 200
    approved = service.approvals[0][0]["listings"]
    assert isinstance(approved, HeaderTokenPortableHttp)
    assert approved.header_tokens["key"].get_secret_value() == _SECRET
    assert _SECRET not in response.text + repr(logs.records)


def test_setup_accepts_oauth2_client_credentials_only_in_browser_approval(
    logged_workspace: TestClient, service: SetupService, logs: MemoryAccessLogSink,
) -> None:
    body = {
        "origin": "https://api.example", "authentication_type": "oauth2", "token_endpoint": "https://auth.example/token",
        "client_id": "private-client", "client_secret": _SECRET, "scopes": ["issues:read"],
    }
    response = logged_workspace.post(
        f"{_PATH}/approve", json={"configuration": {}, "http_targets": {"listings": body}}, headers=_HEADERS,
    )

    assert response.status_code == 200
    approved = service.approvals[0][0]["listings"]
    assert isinstance(approved, OAuth2PortableHttp)
    assert approved.client_secret.get_secret_value() == _SECRET
    for private in (_SECRET, "private-client", "auth.example"):
        assert private not in response.text + repr(logs.records)


def test_settings_only_approval_uses_empty_targets(workspace: TestClient, service: SetupService) -> None:
    assert isinstance(service.result, WaitingForUser)
    service.result = replace(service.result, targets=())
    body = {"configuration": {"region": "west"}, "http_targets": {}}

    response = workspace.post(f"{_PATH}/approve", json=body, headers=_HEADERS)

    assert response.status_code == 200
    assert service.approvals == [({}, {"region": "west"})]


def test_setup_reports_configuration_changed(workspace: TestClient, service: SetupService) -> None:
    service.result = NeedsAttention(_SETUP_ID, utc_now(), "configuration_changed")

    response = workspace.get(_PATH)

    assert response.json() == {"status": "needs_attention", "reason": "configuration_changed"}


def test_approval_errors_identify_only_known_target_and_field(
    validation_workspace: TestClient, service: SetupService, subtests: pytest.Subtests,
) -> None:
    cases = (
        ({"origin": "https://api.example", "authentication_type": "oauth2", "client_secret": _SECRET, "client_id": "id",
          "token_endpoint": f"https://token.example/path?secret={_SECRET}", "scopes": []}, "token_endpoint"),
        ({"origin": "https://bad.example/private", "authentication_type": "bearer", "bearer_token": _SECRET}, "origin"),
        ({"origin": "https://api.example", "authentication_type": "none", "bearer_token": _SECRET}, "bearer_token"),
        ({"origin": "https://api.example", "authentication_type": "bearer"}, "bearer_token"),
        ({"origin": "https://api.example", "authentication_type": "bearer", "bearer_token": "x" * 4097}, "bearer_token"),
        ({"origin": "https://api.example", "authentication_type": "header_token", "header_tokens": {"key": _SECRET + " "}}, "header_tokens"),
        ({"origin": "https://api.example", "authentication_type": "header_token", "header_tokens": {_SECRET: "valid"}}, "header_tokens"),
        ({"authentication_type": _SECRET}, "authentication_type"),
        ({"origin": _SECRET}, "authentication_type"),
    )
    for index, (target, field) in enumerate(cases):
        with subtests.test(case=index, field=field):
            body = {"configuration": {}, "http_targets": {"listings": target, "untrusted": target}}
            call_start = len(service.calls)
            approval_count = len(service.approvals)

            response = validation_workspace.post(f"{_PATH}/approve", json=body, headers=_HEADERS)

            assert response.status_code == 422
            assert response.json() == {"detail": [{"loc": ["body", "http_targets", "listings", field]}]}
            assert service.calls[call_start:] == [("status", _SETUP_ID)]
            assert len(service.approvals) == approval_count


def test_approval_configuration_errors_hide_keys_and_values(
    validation_workspace: TestClient, service: SetupService, subtests: pytest.Subtests,
) -> None:
    for case, configuration in (("non-string", {_SECRET: 42}), ("oversized", {"region": "x" * 1025}), ("null", None)):
        with subtests.test(case=case):
            body = {"configuration": configuration, "http_targets": {}}
            call_count = len(service.calls)

            response = validation_workspace.post(f"{_PATH}/approve", json=body, headers=_HEADERS)

            assert response.status_code == 422
            assert response.json() == {"detail": [{"loc": ["body", "configuration"]}]}
            assert len(service.calls) == call_count


@pytest.mark.parametrize("count,status", [(16, 200), (17, 422)])
@pytest.mark.parametrize("mode", ["bearer", "header_token"])
def test_approval_bounds_targets_with_maximum_escaped_tokens(
    validation_workspace: TestClient, service: SetupService, count: int, status: int, mode: str,
) -> None:
    token = b"\\u0061" * 4096
    if mode == "header_token":
        slots = b",".join(f'"slot_{i}":"'.encode() + token + b'"' for i in range(16))
        target = b'{"origin":"https://api.example","authentication_type":"header_token","header_tokens":{' + slots + b'}}'
    else:
        target = b'{"origin":"https://api.example","authentication_type":"bearer","bearer_token":"' + token + b'"}'
    targets = b",".join(f'"target_{index}":'.encode() + target for index in range(count))
    body = b'{"configuration":{},"http_targets":{' + targets + b'}}'

    response = validation_workspace.post(
        f"{_PATH}/approve", content=body, headers={**_HEADERS, "Content-Type": "application/json"},
    )

    assert response.status_code == status
    assert bool(service.approvals) == (status == 200)


@pytest.fixture
def publish_setup(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    publish = AsyncMock(return_value=None)
    monkeypatch.setattr(ManagedPortableAdministration, "publish_setup", publish)
    return publish


def test_retired_http_publication_route_is_not_mounted(workspace: TestClient, publish_setup: AsyncMock) -> None:
    path = f"/api/admin/connectors/portable/http-setup/{_SETUP_ID}/publish"
    response = workspace.post(path, json=_PUBLICATION, headers=_HEADERS)
    assert response.status_code == 404
    assert response.json() == _NOT_FOUND
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    publish_setup.assert_not_awaited()


def test_setup_publication_confirms_only_the_requested_revision(
    workspace: TestClient, publish_setup: AsyncMock, service: SetupService,
) -> None:
    response = workspace.post(_PUBLISH_PATH, json=_PUBLICATION, headers=_HEADERS)

    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    publish_setup.assert_awaited_once_with(_CONNECTOR_ID, _SETUP_ID, _REVISION_ID)
    assert not service.calls


@pytest.mark.parametrize("error,status", [
    (ManagedConnectorNotFound(), 404),
    (PortableRuntimeConflict("unchecked"), 409),
    (PortableRuntimeUnavailable(), 503),
    (ManagedCatalogUnavailable(), 503),
])
def test_setup_publication_never_confirms_failed_or_uncertain_writes(
    validation_workspace: TestClient, publish_setup: AsyncMock, error: Exception, status: int,
) -> None:
    publish_setup.side_effect = error

    response = validation_workspace.post(_PUBLISH_PATH, json=_PUBLICATION, headers=_HEADERS)

    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    if status == 404:
        assert response.json() == _NOT_FOUND


@pytest.mark.parametrize("body", [
    {"connector_id": str(_CONNECTOR_ID)},
    {"active_revision_id": str(_REVISION_ID)},
    {**_PUBLICATION, "connector_id": _SECRET},
    {**_PUBLICATION, "active_revision_id": _REVISION_ID.hex},
    {**_PUBLICATION, "active_revision_id": 1},
    {**_PUBLICATION, "token": _SECRET},
])
def test_setup_publication_requires_exact_identifiers(
    validation_workspace: TestClient, publish_setup: AsyncMock, body: dict[str, object],
) -> None:
    response = validation_workspace.post(_PUBLISH_PATH, json=body, headers=_HEADERS)

    assert response.status_code == 422
    assert _SECRET not in response.text
    publish_setup.assert_not_awaited()


def test_setup_publication_rejects_non_json_content_type(validation_workspace: TestClient, publish_setup: AsyncMock) -> None:
    response = validation_workspace.post(_PUBLISH_PATH, json=_PUBLICATION, headers={**_HEADERS, "Content-Type": "text/plain"})

    assert response.status_code == 422
    publish_setup.assert_not_awaited()


def test_setup_cancel_requires_no_body_and_returns_terminal_reason(
    workspace: TestClient, service: SetupService,
) -> None:
    response = workspace.post(f"{_PATH}/cancel", headers=_HEADERS)

    assert response.status_code == 200
    assert response.json() == {"status": "needs_attention", "reason": "cancelled"}
    assert service.calls == [("cancel", _SETUP_ID)]


@pytest.mark.parametrize("suffix,cases", [
    ("/approve", (
        ("private-origin", b'{"authentication_type":"bearer","bearer_token":"unique-token-dont-echo","origin":"https://bad.example/private"}'),
        ("unexpected-bearer", b'{"authentication_type":"none","bearer_token":"unique-token-dont-echo","origin":"https://api.example"}'),
        ("unknown-authentication", b'{"authentication_type":"unique-token-dont-echo"}'),
        ("extra-field", b'{"authentication_type":"none","unique-token-dont-echo":"extra-field"}'),
        ("duplicate-authentication", b'{"authentication_type":"none","authentication_type":"unique-token-dont-echo"}'),
        ("duplicate-target", b'{"configuration":{},"http_targets":{"maps":{},"maps":{"authentication_type":"unique-token-dont-echo"}}}'),
        ("extra-key", b'{"configuration":{},"http_targets":{},"unique-token-dont-echo":true}'),
        ("oversized", b'{"configuration":{},"http_targets":{}}' + b" " * 7_000_000),
        ("missing-targets", b'{"configuration":{}}'),
        ("missing-configuration", b'{"http_targets":{}}'),
    )),
    ("/cancel", (
        ("cancel-body", b'{"bearer_token":"unique-token-dont-echo"}'),
    )),
    ("/publish", (
        ("duplicate-connector", f'{{"connector_id":"{_SECRET}","connector_id":"{_CONNECTOR_ID}","active_revision_id":"{_REVISION_ID}"}}'.encode()),
        ("oversized", b" " * 1025),
    )),
], ids=["approve", "cancel", "publish"])
def test_setup_invalid_bodies_never_reach_service_or_echo_data(
    invalid_body_workspace: TestClient, service: SetupService, logs: MemoryAccessLogSink, publish_setup: AsyncMock,
    suffix: str, cases: tuple[tuple[str, bytes], ...], subtests: pytest.Subtests,
) -> None:
    for case, body in cases:
        with subtests.test(case=case):
            publish_count = publish_setup.await_count
            _assert_private_rejection(invalid_body_workspace, service, logs, suffix, body)
            assert publish_setup.await_count == publish_count


def test_mounted_setup_redacts_malformed_credentials(
    logged_workspace: TestClient, service: SetupService, logs: MemoryAccessLogSink,
) -> None:
    _assert_private_rejection(logged_workspace, service, logs, "/approve", b'{"bearer_token":"unique-token-dont-echo"')


def _assert_private_rejection(
    client: TestClient, service: SetupService, logs: MemoryAccessLogSink, suffix: str, body: bytes,
) -> None:
    template = _PUBLISH_TEMPLATE if suffix == "/publish" else _PROPOSAL_TEMPLATE + suffix
    log_start = len(logs.records)
    call_count = len(service.calls)
    response = client.post(
        template.format(setup_id=_SETUP_ID), content=body, headers={**_HEADERS, "Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert _SECRET not in response.text
    assert len(service.calls) == call_count
    record, = logs.records[log_start:]
    assert record.route_template == template
    assert _SECRET not in repr(record)


@pytest.mark.parametrize("action", ["cancel", "publish"])
def test_setup_post_denies_foreign_missing_origin_or_explicit_credentials(
    workspace: TestClient, service: SetupService, publish_setup: AsyncMock, subtests: pytest.Subtests, action: str,
) -> None:
    path = _PUBLISH_PATH if action == "publish" else f"{_PATH}/{action}"
    for reason, headers in (
        ("foreign origin", {"Origin": "http://127.0.0.1:24912"}),
        ("cross-site", {"Origin": _ORIGIN, "Sec-Fetch-Site": "cross-site"}),
        ("bearer", {"Origin": _ORIGIN, "Authorization": "Bearer bundled-test-bearer"}),
        ("agent", {"Origin": _ORIGIN, "Authorization": "Bearer umbod_agent_v1_untrusted"}),
        ("missing origin", {}),
    ):
        with subtests.test(reason=reason):
            response = workspace.post(path, headers=headers, json=_PUBLICATION if action == "publish" else None)
            assert response.status_code == 404
            assert response.json() == _NOT_FOUND
            assert service.calls == []
            publish_setup.assert_not_awaited()


@pytest.mark.parametrize("method,suffix", [("GET", ""), ("POST", "/approve"), ("POST", "/cancel"), ("POST", "/publish")])
def test_setup_rechecks_authoring_switch(
    workspace: TestClient, service: SetupService, publish_setup: AsyncMock, method: str, suffix: str,
) -> None:
    set_portable_authoring(workspace, False, _HEADERS)

    path = _PUBLISH_PATH if suffix == "/publish" else f"{_PATH}{suffix}"
    response = workspace.request(method, path, headers=_HEADERS)

    assert response.status_code == 404
    assert response.json() == _NOT_FOUND
    assert service.calls == []
    publish_setup.assert_not_awaited()


@pytest.mark.parametrize("packaged,administrator,subject", [
    (False, False, None),
    (True, False, None),
    (True, True, "different-local-subject"),
])
def test_setup_denies_non_administrator_or_mismatched_simulation_identity(
    service: SetupService, packaged: bool, administrator: bool, subject: str | None,
) -> None:
    caller = CallerContext(
        authentication=AuthenticationProvenance.LOCAL_SIMULATION,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value=LOCAL_DEVELOPMENT_ISSUER), subject=subject),
    ) if subject is not None else None
    settings = _settings(packaged=packaged, administrator=administrator)
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
    app = _application(factories, service, caller=caller)
    with TestClient(app, base_url=_ORIGIN, follow_redirects=False) as client:
        system = create_system_settings_service_with_defaults(runtime.database, defaults=ConfiguredSystemSettingsDefaults(settings))
        assert client.portal is not None
        assert client.portal.call(
            system.set_portable_connectors_enabled, "administrator", UpdatePortableConnectorSettings(portable_connectors_enabled=True),
        )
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
    validation_workspace: TestClient, service: SetupService, failure: SetupFailure, status: int,
) -> None:
    service.result = failure

    response = validation_workspace.get(_PATH)

    assert response.status_code == status
    if failure.code == "configuration_failed":
        assert response.json() == {"detail": [{"loc": ["body", "configuration"]}]}
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
