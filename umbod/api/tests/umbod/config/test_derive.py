import jwt
from pytest import MonkeyPatch, mark, raises

from tests.umbod.config.operator_config import build_config_from_env as _config
from umbod.config import redact_app_config
from umbod.core.callers import LOCAL_SIMULATION_ISSUER


def test_mcp_ignores_exposure_environment_variables(monkeypatch: MonkeyPatch) -> None:
    config = _config(
        monkeypatch,
        UMBOD_MCP_PROVIDER_EXPOSURE="not-json",
        UMBOD_MCP_TOOL_EXPOSURE="codemode",
    )

    mcp = config.mcp.model_dump()
    assert "provider_exposure" not in mcp
    assert "connector_tool_exposure_mode" not in mcp


def test_access_logging_is_disabled_by_default(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.delenv("UMBOD_ACCESS_LOG_ENABLED", raising=False)

    assert _config(monkeypatch).runtime.access_log_enabled is False


@mark.parametrize(("value", "enabled"), [("true", True), ("false", False)])
def test_access_logging_can_be_configured(monkeypatch: MonkeyPatch, value: str, enabled: bool) -> None:
    assert _config(monkeypatch, UMBOD_ACCESS_LOG_ENABLED=value).runtime.access_log_enabled is enabled


@mark.parametrize("issuer_claims", [{}, {"iss": LOCAL_SIMULATION_ISSUER}])
def test_local_simulation_rest_uses_the_subject_from_the_mcp_test_token(
    monkeypatch: MonkeyPatch, issuer_claims: dict[str, str],
) -> None:
    token = jwt.encode({"sub": "custom-local-user", "email": "local@example.test", **issuer_claims}, key="", algorithm="none")
    config = _config(monkeypatch, UMBOD_MCP_TEST_BEARER_TOKEN=token)

    assert config.admin_authentication.simulated_user_id == "custom-local-user"


def test_local_simulation_ignores_the_removed_rest_subject_override(monkeypatch: MonkeyPatch) -> None:
    config = _config(monkeypatch, UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_ID="another-local-user")

    assert config.admin_authentication.simulated_user_id == "local-test-user"


@mark.parametrize(
    ("identity_claims", "message"),
    [
        ({}, "nonblank sub"),
        ({"sub": " user "}, "nonblank sub"),
        ({"sub": "user", "email": ""}, "nonblank email"),
        ({"sub": "user", "iss": "https://issuer.example.test"}, "must omit iss"),
    ],
)
def test_local_simulation_rejects_invalid_test_token_identity(
    monkeypatch: MonkeyPatch, identity_claims: dict[str, str], message: str,
) -> None:
    token = jwt.encode({"email": "local@example.test", **identity_claims}, key="", algorithm="none")
    with raises(ValueError, match=message):
        _config(monkeypatch, UMBOD_MCP_TEST_BEARER_TOKEN=token)


def test_local_simulation_rejects_malformed_test_token(monkeypatch: MonkeyPatch) -> None:
    with raises(ValueError, match="UMBOD_MCP_TEST_BEARER_TOKEN must be a JWT for Local simulation"):
        _config(monkeypatch, UMBOD_MCP_TEST_BEARER_TOKEN="malformed")


def test_redaction_masks_secrets(monkeypatch: MonkeyPatch) -> None:
    config = _config(
        monkeypatch,
        UMBOD_PROFILE="production",
        UMBOD_AUTH="auth0",
        UMBOD_OIDC_DOMAIN="example.eu.auth0.com",
        UMBOD_OIDC_CLIENT_ID="client-id",
        UMBOD_OIDC_CLIENT_SECRET="super-secret",
        UMBOD_OIDC_AUDIENCE="https://api.example.com",
        UMBOD_ROOT_SECRET="production-root-secret-with-sufficient-entropy",
    )

    redacted = redact_app_config(config)

    assert redacted["oidc"]["client_secret"] == "***"
    assert redacted["oauth_storage"]["encryption_key"] == "***"
    assert redacted["oidc"]["client_id"] == "client-id"
