import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from umbod.rest.activity import admin_router

from .conftest import ADMIN, BASE, ActivityApi

_WINDOW = {"from": "2026-11-11T12:00:00Z", "to": "2026-11-12T12:00:00Z"}


@pytest.mark.parametrize("path", ["/summary", "/operations", "/conversations", "/mcp/summary", "/collection"])
def test_activity_routes_require_authentication(disabled_harness_api: ActivityApi, path: str) -> None:
    response = disabled_harness_api.client.get(BASE + path, params=_WINDOW)

    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"


def test_activity_rejects_wrong_issuer_and_unresolved_subject(disabled_harness_api: ActivityApi) -> None:
    api = disabled_harness_api
    path = BASE + "/mcp/summary"
    wrong_issuer = api.client.get(path, params=_WINDOW, headers=api.headers("alice", "https://wrong.test/"))
    unresolved = api.client.get(path, params=_WINDOW, headers=api.headers(""))

    assert wrong_issuer.status_code == 401
    assert unresolved.status_code == 403
    assert wrong_issuer.headers["cache-control"] == unresolved.headers["cache-control"] == "no-store"


_RESOURCES = (
    "/harnesses", "/summary", "/operations", "/operations/{operation_id}",
    "/conversations", "/conversations/{conversation_id}", "/mcp/summary", "/collection",
)


def test_admin_router_fails_closed_without_admin_middleware() -> None:
    app = FastAPI()
    app.include_router(admin_router)
    with TestClient(app) as client:
        for resource in _RESOURCES:
            path = "/activity" + resource.format(operation_id="guess", conversation_id="guess")
            assert client.get(path).status_code == 403


def test_admin_activity_requires_membership_on_every_direct_route(unseeded_api: ActivityApi) -> None:
    api = unseeded_api
    for resource in _RESOURCES:
        path = ADMIN + resource.format(operation_id="guess", conversation_id="guess")
        assert api.client.get(path).status_code == 401
        denied = api.client.get(path, headers=api.headers("member"))
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"


def test_activity_routes_have_distinct_operation_ids_and_no_legacy_queries(unseeded_api: ActivityApi) -> None:
    api = unseeded_api
    assert api.client.get("/activity/summary", params=_WINDOW).status_code == 404
    identifiers = set()
    for app in (api.personal_app, api.admin_app):
        paths = app.openapi()["paths"]
        assert "/telemetry/log-counts" not in paths
        for resource in _RESOURCES:
            identifiers.add(paths["/activity" + resource]["get"]["operationId"])
    assert len(identifiers) == len(_RESOURCES) * 2
