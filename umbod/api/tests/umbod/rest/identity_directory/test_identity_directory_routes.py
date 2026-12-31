from time import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.identity_directory.models import DirectoryScope, ObservedUser
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

ISSUER = "https://identity.example.com/"


def observed_users(
    client: TestClient, factories: ConnectorApiDependencyFactories,
) -> tuple[ObservedUser, ...]:
    assert client.portal is not None
    directory = DatabaseIdentityDirectory(factories.persistence_runtime.database)
    scope = DirectoryScope(issuer=ISSUER, claim="permissions", query="", limit=50)
    return client.portal.call(directory.search_users, scope).users


def headers(key: rsa.RSAPrivateKey, **changes: object) -> dict[str, str]:
    claims = {
        "iss": ISSUER,
        "aud": "umbod-api",
        "sub": "user",
        "admins": ["admin"],
        "permissions": [" Team/a ", "team", "", None, {"secret": "value"}, 12],
        "exp": int(time()) + 600,
        **changes,
    }
    return {
        "Authorization": "Bearer "
        + jwt.encode(claims, key, algorithm="RS256", headers={"kid": "trusted"})
    }


def test_ordinary_user_observation_and_admin_only_scoped_search(
    client: TestClient, signing_key: rsa.RSAPrivateKey
) -> None:
    admin_headers = headers(signing_key)
    namespaces = client.get(
        "/api/admin/filesystem/namespaces", headers=admin_headers
    ).json()
    user_headers = headers(signing_key, admins=[])
    assert (
        client.post("/api/me/identity-observations", headers=user_headers).status_code
        == 204
    )
    for route in ("groups", "users"):
        assert (
            client.get(
                "/api/admin/identity-directory/" + route, headers=user_headers
            ).status_code
            == 403
        )
        assert client.get("/api/admin/identity-directory/" + route).status_code == 401
    admin_headers = headers(signing_key)
    result = client.get("/api/admin/identity-directory/groups", headers=admin_headers)
    assert result.status_code == 200
    assert set(result.json()) == {"issuer", "claim", "groups", "has_more"}
    assert result.json()["issuer"] == ISSUER
    assert result.json()["claim"] == "permissions"
    assert [group["value"] for group in result.json()["groups"]] == [" Team/a ", "team"]
    assert client.get("/api/admin/groups", headers=admin_headers).json() == {
        "groups": []
    }
    assert (
        client.get("/api/admin/filesystem/namespaces", headers=admin_headers).json()
        == namespaces
    )
    users = client.get(
        "/api/admin/identity-directory/users", headers=admin_headers
    ).json()["users"]
    [user] = users
    assert set(user) == {"user_id", "name"}
    assert user["name"] == ""
    path = "/api/admin/identity-directory/users/" + user["user_id"]
    assert client.get(path, headers=admin_headers).json() == user
    anonymous = client.get(path)
    assert anonymous.status_code == 401
    assert anonymous.headers["cache-control"] == "no-store"
    assert anonymous.json() == {"detail": "Unauthorized"}


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://wrong/"},
        {"sub": " "},
        {"sub": ""},
        {"exp": 0},
        {"aud": "wrong"},
    ],
)
def test_invalid_identity_is_rejected(
    client: TestClient, signing_key: rsa.RSAPrivateKey, changes: dict[str, object]
) -> None:
    assert (
        client.post(
            "/api/me/identity-observations", headers=headers(signing_key, **changes)
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/admin/identity-directory/users", headers=headers(signing_key)
        ).json()["users"]
        == []
    )


@pytest.mark.parametrize("body", [b"{}", b"null", b" ", b'{"groups":["injected"]}'])
def test_any_payload_is_rejected(
    client: TestClient, signing_key: rsa.RSAPrivateKey, body: bytes
) -> None:
    assert (
        client.post(
            "/api/me/identity-observations", headers=headers(signing_key), content=body
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/api/admin/identity-directory/users", headers=headers(signing_key)
        ).json()["users"]
        == []
    )


def test_group_search_accepts_query_string_limit_and_filters_before_truncation(
    client: TestClient, signing_key: rsa.RSAPrivateKey
) -> None:
    admin = headers(signing_key, permissions=["A", "B Team", "team"])
    assert client.post("/api/me/identity-observations", headers=admin).status_code == 204

    response = client.get(
        "/api/admin/identity-directory/groups?query=EAM&limit=1", headers=admin
    )

    assert response.status_code == 200
    assert [group["value"] for group in response.json()["groups"]] == ["B Team"]
    assert response.json()["has_more"] is True


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=101",
        "issuer=https://override",
        "claim=admins",
        "unexpected=true",
        "query=" + "a" * 1001,
    ],
)
def test_search_rejects_invalid_limits_and_source_overrides(
    client: TestClient, signing_key: rsa.RSAPrivateKey, query: str
) -> None:
    assert (
        client.get(
            "/api/admin/identity-directory/groups?" + query,
            headers=headers(signing_key),
        ).status_code
        == 422
    )


def test_bound_profile_enrichment_never_supplies_groups_or_mixed_verification(
    client: TestClient, signing_key: rsa.RSAPrivateKey,
    observation_factories: ConnectorApiDependencyFactories,
) -> None:
    request_headers = headers(
        signing_key, email="access@example.test", email_verified=True
    )
    profile = jwt.encode(
        {
            "iss": ISSUER,
            "sub": "user",
            "aud": "web-client",
            "exp": int(time()) + 600,
            "name": "Real Name",
            "email": "profile@example.test",
            "permissions": ["id-only"],
        },
        signing_key,
        algorithm="RS256",
        headers={"kid": "trusted"},
    )
    request_headers["X-Auth-Request-Id-Token"] = profile
    assert (
        client.post(
            "/api/me/identity-observations", headers=request_headers
        ).status_code
        == 204
    )
    [user] = observed_users(client, observation_factories)
    assert (user.subject, user.name, user.email, user.email_verification) == (
        "user",
        "Real Name",
        "profile@example.test",
        "unknown",
    )
    groups = client.get(
        "/api/admin/identity-directory/groups", headers=headers(signing_key)
    ).json()["groups"]
    assert "id-only" not in [group["value"] for group in groups]


def test_invalid_profile_falls_back_without_losing_discovery(
    client: TestClient, signing_key: rsa.RSAPrivateKey,
    observation_factories: ConnectorApiDependencyFactories,
) -> None:
    request_headers = headers(
        signing_key,
        permissions=["access"],
        name="Access Name",
        email="access@example.test",
        email_verified=False,
    )
    request_headers["X-Auth-Request-Id-Token"] = "invalid"
    assert (
        client.post(
            "/api/me/identity-observations", headers=request_headers
        ).status_code
        == 204
    )
    [user] = observed_users(client, observation_factories)
    assert (user.subject, user.name, user.email, user.email_verification) == (
        "user",
        "Access Name",
        "access@example.test",
        "unverified",
    )
    groups = client.get(
        "/api/admin/identity-directory/groups", headers=headers(signing_key)
    ).json()["groups"]
    assert [group["value"] for group in groups] == ["access"]


def test_local_simulation_is_accepted_but_not_persisted() -> None:
    config = APISettings(
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        rest={"metrics_enabled": False},
        oidc={"issuer_url": ISSUER, "audience": "umbod-api", "client_id": "web-client"},
    )
    factories = ConnectorApiDependencyFactories.from_settings(config, create_inmemory_runtime())
    with TestClient(create_app_with_dependency_factories(factories)) as transport:
        assert transport.post("/api/me/identity-observations").status_code == 204
        assert observed_users(transport, factories) == ()
        response = transport.get("/api/admin/identity-directory/users")
        assert response.status_code == 401
        assert response.headers["cache-control"] == "no-store"
