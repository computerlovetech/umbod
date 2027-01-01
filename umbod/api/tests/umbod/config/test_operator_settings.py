from pathlib import Path

import pytest
from pydantic import ValidationError
from pytest import MonkeyPatch

from umbod.config import OperatorSettings, load_app_config_without_env_file, load_server_app_config


def _operator(monkeypatch: MonkeyPatch, **env: str) -> OperatorSettings:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return OperatorSettings(_env_file=None)


def test_defaults_are_local_dev_profile() -> None:
    operator = OperatorSettings(_env_file=None)

    assert operator.profile == "local"
    assert operator.auth is None
    assert operator.public_site_origin == "http://localhost:3010"
    assert operator.public_api_origin == "http://localhost:18010"
    assert operator.public_mcp_origin == "http://localhost:8011"
    assert operator.rest_port == 8000
    assert operator.rest_metrics_port == 8001
    assert operator.mcp_metrics_port == 8012


@pytest.mark.parametrize(("raw", "expected"), [(None, None), ("true", True), ("off", False)])
def test_deletion_approval_default_loads_through_app_config(
    monkeypatch: MonkeyPatch, raw: str | None, expected: bool | None,
) -> None:
    key = "UMBOD_REQUIRE_MCP_FILE_DELETION_APPROVAL"
    if raw is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, raw)

    assert load_app_config_without_env_file().filesystem.require_mcp_file_deletion_approval is expected


def test_invalid_deletion_approval_default_fails_config_loading(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_REQUIRE_MCP_FILE_DELETION_APPROVAL", "sometimes")

    with pytest.raises(ValidationError, match="require_mcp_file_deletion_approval"):
        load_app_config_without_env_file()


@pytest.mark.usefixtures("isolated_operator_environment")
def test_server_user_grants_override_dotenv_with_process_setting(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "UMBOD_ROOT_SECRET=server-root-secret-with-sufficient-entropy\n"
        "UMBOD_AUTH=dev\n"
        "UMBOD_PERMISSIONS_USER_GRANTS_ENABLED=true\n"
    )

    assert load_server_app_config(str(env_file)).permissions.user_grants_enabled is True

    monkeypatch.setenv("UMBOD_PERMISSIONS_USER_GRANTS_ENABLED", "false")
    assert load_server_app_config(str(env_file)).permissions.user_grants_enabled is False


def test_invalid_user_grants_setting_fails_config_loading(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_PERMISSIONS_USER_GRANTS_ENABLED", "sometimes")

    with pytest.raises(ValidationError, match="permissions_user_grants_enabled"):
        load_app_config_without_env_file()


def test_rest_ports_read_canonical_names(monkeypatch: MonkeyPatch) -> None:
    operator = _operator(
        monkeypatch,
        UMBOD_REST_PORT="9000",
        UMBOD_REST_METRICS_PORT="9001",
    )

    assert operator.rest_port == 9000
    assert operator.rest_metrics_port == 9001


def test_mcp_metrics_port_reads_canonical_name(monkeypatch: MonkeyPatch) -> None:
    operator = _operator(monkeypatch, UMBOD_MCP_METRICS_PORT="9012")

    assert operator.mcp_metrics_port == 9012


def test_mcp_administrator_feature_defaults_to_enabled() -> None:
    operator = OperatorSettings(_env_file=None)

    assert operator.feature_mcp_administrator_enabled is True


def test_mcp_administrator_feature_reads_canonical_name(
    monkeypatch: MonkeyPatch,
) -> None:
    operator = _operator(
        monkeypatch,
        UMBOD_FEATURE_MCP_ADMINISTRATOR_ENABLED="false",
    )

    assert operator.feature_mcp_administrator_enabled is False
    assert load_app_config_without_env_file().feature_toggles.mcp_administrator_enabled is False


def test_topology_reads_canonical_names(monkeypatch: MonkeyPatch) -> None:
    operator = _operator(
        monkeypatch,
        UMBOD_PUBLIC_SITE_ORIGIN="https://admin.example.com",
        UMBOD_PUBLIC_API_ORIGIN="https://api.example.com",
        UMBOD_PUBLIC_MCP_ORIGIN="https://mcp.example.com",
        UMBOD_INTERNAL_API_ORIGIN="http://api:8000",
    )

    assert operator.public_site_origin == "https://admin.example.com"
    assert operator.public_api_origin == "https://api.example.com"
    assert operator.public_mcp_origin == "https://mcp.example.com"
    assert operator.internal_api_origin == "http://api:8000"


def test_legacy_topology_names_have_no_effect(monkeypatch: MonkeyPatch) -> None:
    operator = _operator(
        monkeypatch,
        PUBLIC_SITE_BASE_URL="https://legacy-site.example.com",
        PUBLIC_API_BASE_URL="https://legacy-api.example.com",
        PUBLIC_MCP_BASE_URL="https://legacy-mcp.example.com",
        PRIVATE_API_BASE_URL="http://legacy-api:8000",
    )

    assert operator.public_site_origin == "http://localhost:3010"
    assert operator.public_api_origin == "http://localhost:18010"
    assert operator.public_mcp_origin == "http://localhost:8011"
    assert operator.internal_api_origin == ""


def test_required_scopes_parses_comma_separated_value(monkeypatch: MonkeyPatch) -> None:
    operator = _operator(monkeypatch, UMBOD_OIDC_REQUIRED_SCOPES="openid,email, profile")

    assert operator.oidc_required_scopes == ["openid", "email", "profile"]


def test_legacy_backend_aliases_have_no_effect(monkeypatch: MonkeyPatch) -> None:
    operator = _operator(
        monkeypatch,
        UMBOD_OAUTH_STORAGE_ENCRYPTION_KEY="legacy-key",
        UMBOD_MCP_PERMISSION_GROUP_CLAIM="roles",
    )

    assert "token_encryption_key" not in operator.model_dump()
    assert operator.mcp_permission_claim is None


def test_admin_and_mcp_claims_are_independent(monkeypatch: MonkeyPatch) -> None:
    operator = _operator(
        monkeypatch,
        UMBOD_ADMIN_MEMBERSHIP_CLAIM="https://example.com/claims/groups",
        UMBOD_MCP_PERMISSION_CLAIM="groups",
    )

    assert operator.admin_membership_claim == "https://example.com/claims/groups"
    assert operator.mcp_permission_claim == "groups"


def test_default_load_is_zero_config_local() -> None:
    config = load_app_config_without_env_file()

    assert config.admin_authentication.environment == "development"
    assert config.admin_authentication.mode == "simulation"
    assert config.admin_authentication.simulated_admin is True
    assert config.mcp.auth_mode == "single_test_user"
    assert config.connector_store.type == "sqlite"
    assert config.connector_store.sqlite_path == ".data/umbod.sqlite3"
    assert config.cors.origins == ["http://localhost:3010"]
