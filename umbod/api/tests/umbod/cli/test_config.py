import json

import pytest
from typer.testing import CliRunner

from umbod.cli.config import ShowCommand
from umbod.cli.main import app
from umbod.config import load_app_config


@pytest.fixture(autouse=True)
def isolated_operator_environment(
    monkeypatch: pytest.MonkeyPatch,
    _isolated_cli_environment: None,
) -> None:
    monkeypatch.setenv("UMBOD_PROFILE", "local")
    monkeypatch.delenv("UMBOD_AUTH", raising=False)
    monkeypatch.setenv("UMBOD_APP_NAME", "cli-instance")


def test_config_show_without_local_root_only_includes_auth_mode_for_mcp() -> None:
    invocation = CliRunner().invoke(app, ["config", "show"])

    assert invocation.exit_code == 0, invocation.output
    result = json.loads(invocation.stdout)

    assert list(result) == [
        "admin_authentication",
        "connector_store",
        "endpoints",
        "mcp",
        "oidc",
        "runtime",
    ]
    assert result["runtime"]["app_name"] == "cli-instance"
    assert result["runtime"]["profile"] == "local"
    assert result["runtime"]["auth"] == "simulation"
    assert result["runtime"]["deployment_mode"] == "standalone"
    assert result["admin_authentication"]["environment"] == "local"
    assert result["mcp"] == {"auth_mode": "single_test_user"}
    assert result["oidc"] == {"provider": "google"}


def test_config_show_advanced_uses_public_allow_list(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("UMBOD_AUTH", "google")
    monkeypatch.setenv("UMBOD_OIDC_CLIENT_ID", "cli-client")
    monkeypatch.setenv("UMBOD_OIDC_AUDIENCE", "cli-client")
    monkeypatch.setenv("UMBOD_OIDC_ISSUER_URL", "https://accounts.google.com")
    monkeypatch.setenv("UMBOD_OIDC_CLIENT_SECRET", "cli-secret")
    assert load_app_config(".env").oidc.client_secret == "cli-secret"

    ShowCommand()(advanced=True)
    result = json.loads(capsys.readouterr().out)
    serialized = json.dumps(result)

    assert result["runtime"]["app_name"] == "cli-instance"
    assert "client_secret" not in serialized
    assert "cli-secret" not in serialized
    assert "***" not in serialized
