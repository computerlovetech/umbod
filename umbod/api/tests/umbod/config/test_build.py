import pytest
from pytest import MonkeyPatch

from umbod.config import FilesystemRuntimeConfig
from tests.umbod.config.operator_config import build_config_from_env as _config

_ROOT_SECRET = "production-root-secret-with-sufficient-entropy"


def test_local_dev_recipe_uses_simulation_and_single_test_user(monkeypatch: MonkeyPatch) -> None:
    config = _config(monkeypatch)

    assert config.admin_authentication.environment == "development"
    assert config.admin_authentication.mode == "simulation"
    assert config.mcp.auth_mode == "single_test_user"
    assert config.rest.port == 8000
    assert config.rest.metrics_port == 8001
    assert config.mcp.metrics_port == 8012


def test_local_dev_preserves_explicit_directory_issuer_without_enabling_oidc(
    monkeypatch: MonkeyPatch,
) -> None:
    config = _config(
        monkeypatch,
        UMBOD_AUTH="dev",
        UMBOD_OIDC_ISSUER_URL="http://localhost:18010/dev-issuer",
    )

    assert config.permissions.user_grants_enabled is False
    assert config.oidc.issuer_url == "http://localhost:18010/dev-issuer"
    assert config.oidc.config_url == ""
    assert config.admin_authentication.mode == "simulation"
    assert config.mcp.auth_mode == "single_test_user"


@pytest.mark.parametrize(("overrides", "expected"), [
    pytest.param({}, True, id="upstream-default"),
    pytest.param({"UMBOD_PERMISSIONS_USER_GRANTS_ENABLED": "false"}, False, id="disabled"),
])
def test_local_profile_with_upstream_auth_resolves_user_grants(
    monkeypatch: MonkeyPatch, overrides: dict[str, str], expected: bool,
) -> None:
    config = _config(
        monkeypatch,
        UMBOD_PROFILE="local",
        UMBOD_AUTH="google",
        UMBOD_OIDC_CLIENT_ID="client-id",
        UMBOD_OIDC_AUDIENCE="audience",
        UMBOD_OIDC_ISSUER_URL="https://accounts.google.com",
        **overrides,
    )

    assert config.permissions.user_grants_enabled is expected


def test_local_none_recipe_disables_admin_and_mcp_auth(monkeypatch: MonkeyPatch) -> None:
    config = _config(monkeypatch, UMBOD_AUTH="none")

    assert config.admin_authentication.mode == "disabled"
    assert config.mcp.auth_mode == "none"


def test_rest_ports_are_built_from_operator_settings(monkeypatch: MonkeyPatch) -> None:
    config = _config(
        monkeypatch,
        UMBOD_REST_PORT="9000",
        UMBOD_REST_METRICS_PORT="9001",
    )

    assert config.rest.port == 9000
    assert config.rest.metrics_port == 9001


def test_mcp_metrics_port_is_built_from_operator_setting(monkeypatch: MonkeyPatch) -> None:
    config = _config(monkeypatch, UMBOD_MCP_METRICS_PORT="9012")

    assert config.mcp.metrics_port == 9012


def test_cors_origins_default_to_site_origin(monkeypatch: MonkeyPatch) -> None:
    config = _config(monkeypatch, UMBOD_PUBLIC_SITE_ORIGIN="https://admin.example.com")

    assert config.cors.origins == ["https://admin.example.com"]


def test_sqlite_path_derived_from_data_dir(monkeypatch: MonkeyPatch) -> None:
    config = _config(monkeypatch, UMBOD_DATA_DIR="/app/data")

    assert config.connector_store.sqlite_path == "/app/data/umbod.sqlite3"
    assert config.oauth_storage.directory == "/app/data/fastmcp-oauth"


def test_auth0_recipe_derives_discovery_and_jwks(monkeypatch: MonkeyPatch) -> None:
    config = _config(
        monkeypatch,
        UMBOD_PROFILE="production",
        UMBOD_AUTH="auth0",
        UMBOD_PUBLIC_MCP_ORIGIN="https://umbod.computerlove.tech",
        UMBOD_OIDC_DOMAIN="example.eu.auth0.com",
        UMBOD_OIDC_CLIENT_ID="client-id",
        UMBOD_OIDC_CLIENT_SECRET="client-secret",
        UMBOD_OIDC_AUDIENCE="https://api.example.com",
        UMBOD_ROOT_SECRET=_ROOT_SECRET,
    )

    assert config.mcp.auth_mode == "oidc"
    assert config.oidc.provider == "auth0"
    assert config.oidc.config_url == "https://example.eu.auth0.com/.well-known/openid-configuration"
    assert config.oidc.issuer_url == "https://example.eu.auth0.com/"
    assert config.endpoints.mcp_base_url == "https://umbod.computerlove.tech"
    assert config.permissions.user_grants_enabled is True
    assert config.admin_authentication.mode == "jwt"
    assert config.admin_authentication.environment == "production"
    assert (
        config.admin_authentication.jwks_url == "https://example.eu.auth0.com/.well-known/jwks.json"
    )
    assert config.admin_authentication.membership_claim == "permissions"


def test_root_secret_derives_independent_backend_security_keys(
    monkeypatch: MonkeyPatch,
) -> None:
    config = _config(
        monkeypatch,
        UMBOD_PROFILE="production",
        UMBOD_AUTH="auth0",
        UMBOD_OIDC_DOMAIN="example.eu.auth0.com",
        UMBOD_OIDC_CLIENT_ID="client-id",
        UMBOD_OIDC_CLIENT_SECRET="client-secret",
        UMBOD_OIDC_AUDIENCE="https://api.example.com",
        UMBOD_ROOT_SECRET=_ROOT_SECRET,
    )

    repeated = _config(monkeypatch, UMBOD_ROOT_SECRET=_ROOT_SECRET)
    secrets = (
        config.oidc.jwt_signing_key,
        config.oauth_storage.encryption_key,
        config.connector_security.configuration_secret,
        config.connector_security.approval_state_key,
        config.filesystem.download_secret,
    )
    repeated_secrets = (
        repeated.oidc.jwt_signing_key,
        repeated.oauth_storage.encryption_key,
        repeated.connector_security.configuration_secret,
        repeated.connector_security.approval_state_key,
        repeated.filesystem.download_secret,
    )
    assert config.filesystem.download_secret not in repr(config)
    assert "download_secret" not in config.filesystem.model_dump()
    assert len(set(secrets)) == 5
    assert all(secrets)
    assert secrets == repeated_secrets


def test_rootless_settings_use_independent_ephemeral_download_keys(monkeypatch: MonkeyPatch) -> None:
    secrets = {
        FilesystemRuntimeConfig().download_secret,
        FilesystemRuntimeConfig().download_secret,
        _config(monkeypatch, UMBOD_ROOT_SECRET="").filesystem.download_secret,
        _config(monkeypatch, UMBOD_ROOT_SECRET="").filesystem.download_secret,
    }
    assert len(secrets) == 4
    assert all(secrets)


def test_removed_purpose_secret_environment_variables_have_no_effect(
    monkeypatch: MonkeyPatch,
) -> None:
    config = _config(
        monkeypatch,
        UMBOD_ROOT_SECRET=_ROOT_SECRET,
        UMBOD_JWT_SIGNING_KEY="ignored-jwt-key",
        UMBOD_TOKEN_ENCRYPTION_KEY="ignored-token-key",
        UMBOD_CONNECTOR_CONFIGURATION_SECRET="ignored-configuration-key",
        UMBOD_CONNECTOR_APPROVAL_STATE_KEY="ignored-approval-key",
    )

    assert config.oidc.jwt_signing_key != "ignored-jwt-key"
    assert config.oauth_storage.encryption_key != "ignored-token-key"
    assert config.connector_security.configuration_secret != "ignored-configuration-key"
    assert config.connector_security.approval_state_key != "ignored-approval-key"


def test_local_empty_root_preserves_empty_internal_security_keys(
    monkeypatch: MonkeyPatch,
) -> None:
    config = _config(monkeypatch, UMBOD_ROOT_SECRET="")

    assert config.oidc.jwt_signing_key == ""
    assert config.oauth_storage.encryption_key == ""
    assert config.connector_security.configuration_secret == ""
    assert config.connector_security.approval_state_key == ""


def test_admin_and_mcp_permission_claims_can_differ(monkeypatch: MonkeyPatch) -> None:
    config = _config(
        monkeypatch,
        UMBOD_PROFILE="production",
        UMBOD_AUTH="auth0",
        UMBOD_OIDC_DOMAIN="example.eu.auth0.com",
        UMBOD_OIDC_CLIENT_ID="client-id",
        UMBOD_OIDC_CLIENT_SECRET="client-secret",
        UMBOD_OIDC_AUDIENCE="https://api.example.com",
        UMBOD_ROOT_SECRET=_ROOT_SECRET,
        UMBOD_ADMIN_MEMBERSHIP_CLAIM="https://api.example.com/claims/groups",
        UMBOD_MCP_PERMISSION_CLAIM="groups",
    )

    assert config.admin_authentication.membership_claim == "https://api.example.com/claims/groups"
    assert config.mcp.permission_group_claim == "groups"
