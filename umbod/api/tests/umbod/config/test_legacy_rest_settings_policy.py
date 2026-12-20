from pytest import MonkeyPatch

from tests.umbod.config.operator_config import build_config_from_env as _config


def test_cors_origins_accepts_comma_separated_env_value(monkeypatch: MonkeyPatch) -> None:
    raw_origins = "http://localhost:3010, http://localhost:5173,,https://example.com"
    expected_origins = [
        "http://localhost:3010",
        "http://localhost:5173",
        "https://example.com",
    ]

    settings = _config(monkeypatch, UMBOD_CORS_ORIGINS=raw_origins)

    assert settings.cors.origins == expected_origins


def test_admin_authentication_production_jwt_derives_jwks_url(monkeypatch: MonkeyPatch) -> None:
    settings = _config(
        monkeypatch,
        UMBOD_PROFILE="production",
        UMBOD_AUTH="auth0",
        UMBOD_OIDC_DOMAIN="identity.example.com",
        UMBOD_OIDC_CLIENT_ID="client-id",
        UMBOD_OIDC_CLIENT_SECRET="client-secret",
        UMBOD_OIDC_AUDIENCE="https://api.example.com",
        UMBOD_ROOT_SECRET="production-root-secret-with-sufficient-entropy",
        UMBOD_ADMIN_GROUP="admin",
    )

    assert settings.admin_authentication.environment == "production"
    assert settings.admin_authentication.mode == "jwt"
    assert (
        settings.admin_authentication.jwks_url
        == "https://identity.example.com/.well-known/jwks.json"
    )
    assert settings.admin_authentication.required_membership == "admin"
