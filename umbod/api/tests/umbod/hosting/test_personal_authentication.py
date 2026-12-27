import json

import pytest
from fastapi.testclient import TestClient

from umbod.hosting import AppConfig, JwtClaims, JwtVerificationError, create_rest_app


class AdminVerifier:
    def verify(self, token: str) -> JwtClaims:
        if token != "administrator-token":
            raise JwtVerificationError("Invalid token")
        return JwtClaims(claims={"sub": "administrator", "groups": ["owners"]})


class PersonalVerifier:
    def verify(self, token: str) -> JwtClaims:
        if token != "personal-token":
            raise JwtVerificationError("Invalid token")
        return JwtClaims(claims={"sub": "alice", "groups": []})


@pytest.mark.parametrize("supplied_user_verifier", [False, True])
def test_admin_verifier_is_never_inherited_by_personal_api(
    supplied_user_verifier: bool,
) -> None:
    settings = AppConfig(
        rest={"metrics_enabled": False},
        admin_authentication={"mode": "jwt", "required_membership": "owners"},
        personal_connections={"enabled": True, "identity_namespace": "test:hosting"},
    )
    app = create_rest_app(
        settings, admin_verifier=AdminVerifier(), oauth_service=None,
        user_verifier=PersonalVerifier() if supplied_user_verifier else None,
    )
    personal_token = "personal-token" if supplied_user_verifier else json.dumps({
        "signature": "trusted", "claims": {"sub": "alice", "groups": []},
    })
    with TestClient(app) as client:
        assert client.get("/api/me/connectors/mcp").status_code == 401
        assert client.get("/api/admin/groups", headers={"Authorization": "Bearer administrator-token"}).status_code == 200
        assert client.get("/api/me/connectors/mcp", headers={"Authorization": "Bearer administrator-token"}).status_code == 401
        assert client.get("/api/me/connectors/mcp", headers={"Authorization": "Bearer " + personal_token}).json() == {"connectors": []}
        assert client.get("/api/admin/groups", headers={"Authorization": "Bearer " + personal_token}).status_code == 401
        assert client.get("/api/me/profile", headers={"Authorization": "Bearer administrator-token"}).status_code == 401
        profile = client.get("/api/me/profile", headers={"Authorization": "Bearer " + personal_token})
        assert profile.status_code == 200
        assert profile.json()["user"]["id"] == "alice"
        assert profile.json()["capabilities"] == {"administration": False}


def test_personal_authentication_hook_rejects_unknown_keywords() -> None:
    with pytest.raises(TypeError, match="unexpected keyword argument 'user_verify'"):
        create_rest_app(
            AppConfig(), admin_verifier=None, oauth_service=None,
            user_verify=PersonalVerifier(),
        )


def test_personal_api_is_not_mounted_without_explicit_policy() -> None:
    app = create_rest_app(
        AppConfig(rest={"metrics_enabled": False}),
        admin_verifier=AdminVerifier(), oauth_service=None, user_verifier=PersonalVerifier(),
    )
    with TestClient(app) as client:
        assert client.get("/api/me/connectors/mcp", headers={"Authorization": "Bearer personal-token"}).status_code == 404
