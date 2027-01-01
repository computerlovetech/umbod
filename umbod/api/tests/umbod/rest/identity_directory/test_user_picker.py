from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.observed_grant_users import observe_grant_user
from tests.support.user_target_http import ISSUER as _ISSUER, user_app, user_http as user_http
from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp
from umbod.config import PermissionsConfig
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry
from umbod.core.identity_directory import store
from umbod.core.identity_directory.models import IdentityObservation, StoredUser, new_user
from umbod.core.identity_directory.schema import USER_TABLE
from umbod.rest.mcp_permissions.dependencies import get_target_registry

_USERS = "/api/admin/identity-directory/users"


def _assert_picker_authorization(client: TestClient, path: str) -> None:
    for token, status in (("ordinary", 403), ("foreign", 401)):
        denied = client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert denied.status_code == status
        assert denied.json() == {"detail": "Forbidden" if status == 403 else "Unauthorized"}
        assert denied.headers["cache-control"] == "no-store"
    anonymous = client.build_request("GET", path)
    del anonymous.headers["Authorization"]
    response = client.send(anonymous)
    assert response.status_code == 401
    assert response.json() == {"detail": "Unauthorized"}
    assert response.headers["cache-control"] == "no-store"


def test_disabled_picker_checks_authorization_before_hiding_observed_users(monkeypatch: pytest.MonkeyPatch) -> None:
    disabled = PermissionsConfig(user_grants_enabled=False)
    with user_app(monkeypatch, create_inmemory_runtime(), disabled) as (client, _, factories, counts):
        assert client.portal is not None
        database = factories.persistence_runtime.database
        user_id = client.portal.call(observe_grant_user, database, _ISSUER, "reader", "Reader")
        counts.reset()
        for path in (f"{_USERS}?query=Reader", f"{_USERS}/{user_id}"):
            response = client.get(path)
            assert response.status_code == 404
            assert response.json() == {"detail": "Permission target not found"}
            assert response.headers["cache-control"] == "no-store"
            _assert_picker_authorization(client, path)
        assert counts.reads[USER_TABLE.name] == 0
        assert not counts.writes


def test_picker_bounds_profile_search_and_loads_exact_user_outside_page(user_http: AdminPermissionHttp) -> None:
    client, _, factories, _ = user_http
    assert client.portal is not None
    database = factories.persistence_runtime.database
    first = client.portal.call(observe_grant_user, database, _ISSUER, "private-one", "A")
    second = client.portal.call(observe_grant_user, database, _ISSUER, "private-two", "B")
    foreign = client.portal.call(observe_grant_user, database, "other", "private-one", "A")

    page = client.get(_USERS, params={"query": "PROFILE@", "limit": 1})
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    assert page.json() == {"users": [{"user_id": first, "name": "A"}], "has_more": True}
    assert client.get(_USERS, params={"query": "private"}).json() == {"users": [], "has_more": False}
    initial = {"users": [{"user_id": first, "name": "A"}, {"user_id": second, "name": "B"}], "has_more": False}
    assert client.get(_USERS).json() == initial
    assert client.get(_USERS, params={"query": ""}).json() == initial
    exact = client.get(f"{_USERS}/{second}")
    assert exact.headers["cache-control"] == "no-store"
    assert exact.json() == {"user_id": second, "name": "B"}
    for response in (
        client.get(f"{_USERS}/{foreign}"),
        client.get(f"{_USERS}/{uuid4().hex}"),
    ):
        assert response.status_code == 404
        assert response.json() == {"detail": "Permission target not found"}
        assert response.headers["cache-control"] == "no-store"
    for path in ("?limit=0", "?limit=101", "?query=" + "x" * 1001, "/private"):
        invalid = client.get(_USERS + path)
        assert invalid.status_code == 422
        assert invalid.json() == {"detail": "Invalid permission grant"}
        assert invalid.headers["cache-control"] == "no-store"


def test_picker_does_not_disclose_a_corrupt_identifier(
    user_http: AdminPermissionHttp, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, factories, _ = user_http
    assert client.portal is not None

    def corrupt(observation: IdentityObservation) -> StoredUser:
        return new_user(observation).model_copy(update={"user_id": observation.subject})

    database = factories.persistence_runtime.database
    client.portal.call(observe_grant_user, database, _ISSUER, "first", "A")
    monkeypatch.setattr(store, "new_user", corrupt)
    client.portal.call(observe_grant_user, database, _ISSUER, "private-subject", "B")
    response = client.get(_USERS, params={"limit": 1})
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "Grant storage unavailable"}


def test_picker_rejects_unauthorized_or_unregistered_users_before_directory_access(
    user_http: AdminPermissionHttp,
) -> None:
    client, app, _, counts = user_http

    def without_user() -> GrantTargetRegistry:
        return DEFAULT_TARGET_REGISTRY

    counts.reset()
    for path in (_USERS, f"{_USERS}/{uuid4().hex}"):
        _assert_picker_authorization(client, path)
    app.dependency_overrides[get_target_registry] = without_user
    for path in (_USERS, f"{_USERS}/{uuid4().hex}"):
        response = client.get(path)
        assert response.status_code == 404
        assert response.json() == {"detail": "Permission target not found"}
        assert response.headers["cache-control"] == "no-store"
    assert counts.reads[USER_TABLE.name] == 0


def test_duplicate_user_ids_fail_closed_even_outside_the_page(
    user_http: AdminPermissionHttp, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, factories, _ = user_http
    assert client.portal is not None
    user_id = uuid4().hex

    def duplicate(observation: IdentityObservation) -> StoredUser:
        return new_user(observation).model_copy(update={"user_id": user_id})

    monkeypatch.setattr(store, "new_user", duplicate)
    for name in ("A", "B"):
        client.portal.call(observe_grant_user, factories.persistence_runtime.database, _ISSUER, name, name)
    for path in (f"{_USERS}?limit=1", f"{_USERS}/{user_id}"):
        response = client.get(path)
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"detail": "Grant storage unavailable"}
