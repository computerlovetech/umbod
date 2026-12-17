import pytest

from .conftest import BASE, ActivityApi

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


def test_activity_is_not_an_admin_or_root_endpoint(disabled_harness_api: ActivityApi) -> None:
    api = disabled_harness_api
    admin_headers = api.headers("admin", groups=(api.settings.admin_authentication.required_membership,))
    assert api.client.get("/activity/summary", params=_WINDOW).status_code == 404
    assert api.client.get("/api/admin/activity/summary", params=_WINDOW, headers=admin_headers).status_code == 404
