from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from pytest import MonkeyPatch
from typer.testing import CliRunner

from umbod.cli.main import app
from umbod.hosting import frontend
from umbod.hosting.servers import api

from umbod.cli.api import ServeCommand
from umbod.config import AppConfig


@pytest.mark.parametrize("cli_port,expected_port", [
    pytest.param(None, 9100, id="configured-despite-legacy-port"),
    pytest.param(9200, 9200, id="explicit"),
])
def test_serve_forwards_selected_port_to_hosting(
    monkeypatch: MonkeyPatch, _isolated_cli_environment: None,
    cli_port: int | None, expected_port: int,
) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "testvalidsecret")
    monkeypatch.setenv("UMBOD_PROFILE", "local")
    monkeypatch.setenv("UMBOD_AUTH", "dev")
    monkeypatch.setenv("UMBOD_REST_PORT", "9100")
    monkeypatch.setenv("PORT", "9300")
    validate = Mock()
    run = Mock()
    monkeypatch.setattr("umbod.hosting.servers.api.validate_listener_ports", validate)
    monkeypatch.setattr("umbod.hosting.servers.api.run_api_server", run)

    ServeCommand()(host="127.0.0.1", port=cli_port, reload=False)

    settings = run.call_args.args[0]
    assert isinstance(settings, AppConfig)
    validate.assert_called_once_with(settings, expected_port)
    run.assert_called_once_with(settings, "127.0.0.1", expected_port, False, with_frontend=False)


@pytest.fixture
def api_environment(monkeypatch: MonkeyPatch, _isolated_cli_environment: None) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "test-root-secret")
    monkeypatch.setattr("umbod.cli.api.configure_server_logging", Mock())
    monkeypatch.setattr(api, "configure_server_logging", Mock())
    for key in ("PUBLIC_AUTH0_DOMAIN", "PUBLIC_AUTH0_CLIENT_ID", "PUBLIC_LOGOUT_RETURN_URL"):
        monkeypatch.delenv(key, raising=False)


def test_api_serve_help_describes_frontend_opt_in() -> None:
    result = CliRunner().invoke(app, ["api", "serve", "--help"])
    assert result.exit_code == 0
    assert "--with-frontend" in result.output
    assert "UMBOD_API_WITH_FRONTEND" in result.output
    assert "false" in result.output


@pytest.mark.parametrize("arguments,environment,dotenv,enabled", [
    ([], {}, "", False),
    ([], {"UMBOD_API_WITH_FRONTEND": "false"}, "UMBOD_API_WITH_FRONTEND=true", False),
    ([], {}, "UMBOD_API_WITH_FRONTEND=true", True),
    ([], {"UMBOD_API_WITH_FRONTEND": "true"}, "", True),
    (["--with-frontend"], {"UMBOD_API_WITH_FRONTEND": "false"}, "", True),
])
@pytest.mark.usefixtures("api_environment")
def test_api_launch_selects_frontend(
    tmp_path: Path, monkeypatch: MonkeyPatch,
    arguments: list[str], environment: dict[str, str], dotenv: str, enabled: bool,
) -> None:
    (tmp_path / ".env").write_text(dotenv)
    prepare = Mock()
    run = AsyncMock()
    monkeypatch.setattr(frontend, "prepare_configured_frontend", prepare)
    monkeypatch.setattr(api, "serve_api", run)
    if not enabled:
        monkeypatch.setenv("PUBLIC_AUTH0_DOMAIN", "partial")

    result = CliRunner().invoke(app, ["api", "serve", *arguments], env=environment)

    assert result.exit_code == 0, result.output
    run.assert_called_once()
    if enabled:
        prepare.assert_called_once()
        assert run.call_args.kwargs["configure_app"] is prepare.return_value
    else:
        prepare.assert_not_called()


@pytest.mark.parametrize("arguments", [[], ["--reload"]])
@pytest.mark.parametrize("switch,message", [
    ("not-a-boolean", "UMBOD_API_WITH_FRONTEND"),
    ("true", "200.html"),
])
@pytest.mark.usefixtures("api_environment")
def test_api_preflight_fails_before_launch(
    monkeypatch: MonkeyPatch,
    arguments: list[str], switch: str, message: str,
) -> None:
    monkeypatch.setenv("UMBOD_API_WITH_FRONTEND", switch)
    missing = Mock(side_effect=ValueError("Umbod frontend build is missing 200.html or _app/"))
    monkeypatch.setattr(frontend, "validate_frontend_assets", missing)
    run = AsyncMock()
    supervisor = Mock()
    monkeypatch.setattr(api, "serve_api", run)
    monkeypatch.setattr(api, "ChangeReload", supervisor)

    result = CliRunner().invoke(app, ["api", "serve", *arguments])

    assert result.exit_code == 1
    assert message in result.stderr
    assert "not-a-boolean" not in result.output
    assert "test-root-secret" not in result.output
    run.assert_not_called()
    supervisor.assert_not_called()


@pytest.mark.usefixtures("api_environment")
def test_reload_rebuilds_enabled_frontend_and_rejects_bad_child_configuration(
    monkeypatch: MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(frontend, "validate_frontend_assets", Mock(return_value=tmp_path))
    supervisor = Mock()
    run = AsyncMock()
    monkeypatch.setattr(api, "ChangeReload", supervisor)
    monkeypatch.setattr(api, "serve_api", run)
    (tmp_path / ".env").write_text("UMBOD_API_WITH_FRONTEND=true")

    result = CliRunner().invoke(app, ["api", "serve", "--reload"])
    assert result.exit_code == 0, result.output
    target = supervisor.call_args.kwargs["target"]
    (tmp_path / ".env").write_text("UMBOD_API_WITH_FRONTEND=false")
    target(sockets=[])
    target(sockets=[])
    first, second = run.call_args_list
    assert first.kwargs["configure_app"] is not second.kwargs["configure_app"]

    monkeypatch.setenv("PUBLIC_AUTH0_DOMAIN", "do-not-print")
    with pytest.raises(SystemExit) as failure:
        target(sockets=[])
    assert failure.value.code == 1
    error = capsys.readouterr().err
    assert "logout" in error
    assert "do-not-print" not in error
    assert run.call_count == 2
