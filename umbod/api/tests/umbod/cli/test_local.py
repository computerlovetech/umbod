from pathlib import Path

from pytest import MonkeyPatch
from typer.testing import CliRunner

from umbod.cli import local
from umbod.cli.main import app


def test_local_help_describes_local_mode_without_team_sign_in() -> None:
    result = CliRunner().invoke(app, ["local", "--help"])

    assert result.exit_code == 0, result.output
    assert "Run Umbod in Local mode without team sign-in." in result.output


def test_local_serve_uses_options_from_main_cli(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    invocations: list[tuple[Path, int, int]] = []

    def record_start(data_dir: Path, ui_port: int, mcp_port: int) -> None:
        invocations.append((data_dir, ui_port, mcp_port))

    monkeypatch.setattr(local, "run_local_server", record_start)

    result = CliRunner().invoke(app, [
        "local", "serve", "--data-dir", str(tmp_path), "--ui-port", "18000", "--mcp-port", "18011",
    ])

    assert result.exit_code == 0, result.output
    assert invocations == [(tmp_path, 18000, 18011)]


def test_local_serve_reports_missing_frontend_assets(monkeypatch: MonkeyPatch) -> None:
    def fail_start(data_dir: Path, ui_port: int, mcp_port: int) -> None:
        raise ValueError("Umbod frontend build is missing")

    monkeypatch.setattr(local, "run_local_server", fail_start)

    result = CliRunner().invoke(app, ["local", "serve"])

    assert result.exit_code == 1
    assert "Umbod frontend build is missing" in result.output
