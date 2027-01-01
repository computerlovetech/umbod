import socket
from collections.abc import Callable
from pathlib import Path

import pytest
from pytest import MonkeyPatch
from rich.text import Text
from typer.testing import CliRunner

from umbod.cli import local
from umbod.cli.main import app
from umbod.config import defaults
from umbod.hosting.local.sockets import LocalBinding, LocalPort


def test_local_help_describes_local_mode_without_team_sign_in() -> None:
    result = CliRunner().invoke(app, ["local", "--help"])

    assert result.exit_code == 0, result.output
    assert "Run Umbod in Local mode without team sign-in." in result.output


@pytest.mark.parametrize(("options", "enabled", "log_level"), [
    ([], False, "warning"),
    (["--access-log", "--log-level", "info"], True, "info"),
    (["--no-access-log", "--log-level", "error"], False, "error"),
])
def test_local_serve_uses_options_from_main_cli(
    tmp_path: Path, monkeypatch: MonkeyPatch, options: list[str], enabled: bool, log_level: str,
) -> None:
    invocations: list[tuple[Path, LocalPort, LocalPort, bool, LocalBinding, str]] = []

    def record_start(
        data_dir: Path, ui_port: LocalPort, mcp_port: LocalPort, access_log_enabled: bool, binding: LocalBinding,
        *, log_level: str, installed_connectors: list[Path],
    ) -> None:
        assert installed_connectors == []
        invocations.append((data_dir, ui_port, mcp_port, access_log_enabled, binding, log_level))

    monkeypatch.setattr(local, "run_local_server", record_start)

    result = CliRunner().invoke(app, [
        "local", "serve", "--data-dir", str(tmp_path), "--ui-port", "18000", "--mcp-port", "18011", *options,
    ])

    assert result.exit_code == 0, result.output
    assert invocations == [
        (tmp_path, LocalPort(18000, False), LocalPort(18011, False), enabled, LocalBinding.LOOPBACK, log_level),
    ]


def test_local_serve_rejects_multiple_selection_documents() -> None:
    result = CliRunner().invoke(app, [
        "local", "serve", "--installed-connectors", "first.json", "--installed-connectors", "second.json",
    ])

    assert result.exit_code == 2
    assert "only once" in Text.from_ansi(result.stderr).plain


def test_local_serve_rejects_an_unknown_log_level() -> None:
    result = CliRunner().invoke(app, ["local", "serve", "--log-level", "verbose"], env={"COLUMNS": "160"})

    assert result.exit_code == 2
    error = Text.from_ansi(result.stderr).plain
    assert "Invalid value for '--log-level'" in error
    assert "'verbose' is not one of" in error
    assert "'debug', 'info', 'warning', 'error', 'critical'" in error


def test_container_serve_requires_stable_ports(monkeypatch: MonkeyPatch) -> None:
    invocations: list[tuple[LocalPort, LocalPort, LocalBinding]] = []

    def record_start(
        data_dir: Path, ui_port: LocalPort, mcp_port: LocalPort, access_log_enabled: bool, binding: LocalBinding,
        *, log_level: str, installed_connectors: list[Path],
    ) -> None:
        assert installed_connectors == []
        invocations.append((ui_port, mcp_port, binding))

    monkeypatch.setattr(local, "run_local_server", record_start)

    result = CliRunner().invoke(app, ["local", "serve", "--container"])

    assert result.exit_code == 0, result.output
    assert invocations == [(LocalPort(defaults.REST_PORT, False), LocalPort(defaults.MCP_PORT, False), LocalBinding.CONTAINER)]


def test_local_serve_reports_missing_frontend_assets(monkeypatch: MonkeyPatch) -> None:
    def fail_start(
        data_dir: Path, ui_port: LocalPort, mcp_port: LocalPort, access_log_enabled: bool, binding: LocalBinding,
        *, log_level: str, installed_connectors: list[Path],
    ) -> None:
        assert installed_connectors == []
        raise ValueError("Umbod frontend build is missing")

    monkeypatch.setattr(local, "run_local_server", fail_start)

    result = CliRunner().invoke(app, ["local", "serve"])

    assert result.exit_code == 1
    assert "Umbod frontend build is missing" in result.output


def test_empty_secret_releases_both_listeners_without_announcing_readiness(
    tmp_path: Path, monkeypatch: MonkeyPatch, unused_tcp_port_factory: Callable[[], int],
) -> None:
    monkeypatch.setattr("umbod.hosting.frontend.validate_frontend_assets", lambda: tmp_path)
    (tmp_path / "root-secret").write_text("  \n", encoding="utf-8")
    ui_port, mcp_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    result = CliRunner().invoke(app, [
        "local", "serve", "--data-dir", str(tmp_path), "--ui-port", str(ui_port), "--mcp-port", str(mcp_port),
    ])

    assert result.exit_code == 1
    assert "Local root secret is empty" in result.stderr
    assert "Umbod is ready" not in result.output
    for port in (ui_port, mcp_port):
        with socket.socket() as released:
            released.bind(("127.0.0.1", port))


@pytest.mark.parametrize("option,listener", [("--ui-port", "workspace"), ("--mcp-port", "local MCP")])
def test_local_serve_reports_occupied_explicit_port_without_announcing_readiness(
    tmp_path: Path, monkeypatch: MonkeyPatch, option: str, listener: str,
) -> None:
    def assets_directory() -> Path:
        return tmp_path

    monkeypatch.setattr("umbod.hosting.frontend.validate_frontend_assets", assets_directory)
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        result = CliRunner().invoke(app, ["local", "serve", "--data-dir", str(tmp_path), option, str(port)])

    assert result.exit_code == 1
    assert f"Cannot bind the {listener} listener at 127.0.0.1:{port}: address already in use." in result.stderr
    assert f"choose another with {option}" in result.stderr
    assert "Umbod is ready" not in result.output
    assert "Local MCP endpoint" not in result.output
    assert isinstance(result.exception, SystemExit)
