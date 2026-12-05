import socket
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from pytest import MonkeyPatch
from typer.testing import CliRunner

from umbod.cli import local
from umbod.cli.main import app
from umbod.config import defaults
from umbod.hosting.local_sockets import LocalBinding, LocalPort


def test_local_help_describes_local_mode_without_team_sign_in() -> None:
    result = CliRunner().invoke(app, ["local", "--help"])

    assert result.exit_code == 0, result.output
    assert "Run Umbod in Local mode without team sign-in." in result.output


@pytest.mark.parametrize(("options", "enabled"), [([], False), (["--access-log"], True), (["--no-access-log"], False)])
def test_local_serve_uses_options_from_main_cli(
    tmp_path: Path, monkeypatch: MonkeyPatch, options: list[str], enabled: bool,
) -> None:
    invocations: list[tuple[Path, LocalPort, LocalPort, bool, LocalBinding]] = []

    def record_start(
        data_dir: Path, ui_port: LocalPort, mcp_port: LocalPort, access_log_enabled: bool, binding: LocalBinding,
    ) -> None:
        invocations.append((data_dir, ui_port, mcp_port, access_log_enabled, binding))

    monkeypatch.setattr(local, "run_local_server", record_start)

    result = CliRunner().invoke(app, [
        "local", "serve", "--data-dir", str(tmp_path), "--ui-port", "18000", "--mcp-port", "18011", *options,
    ])

    assert result.exit_code == 0, result.output
    assert invocations == [(tmp_path, LocalPort(18000, False), LocalPort(18011, False), enabled, LocalBinding.LOOPBACK)]


def test_container_serve_requires_stable_ports(monkeypatch: MonkeyPatch) -> None:
    invocations: list[tuple[LocalPort, LocalPort, LocalBinding]] = []

    def record_start(
        data_dir: Path, ui_port: LocalPort, mcp_port: LocalPort, access_log_enabled: bool, binding: LocalBinding,
    ) -> None:
        invocations.append((ui_port, mcp_port, binding))

    monkeypatch.setattr(local, "run_local_server", record_start)

    result = CliRunner().invoke(app, ["local", "serve", "--container"])

    assert result.exit_code == 0, result.output
    assert invocations == [(LocalPort(defaults.REST_PORT, False), LocalPort(defaults.MCP_PORT, False), LocalBinding.CONTAINER)]


def test_local_serve_reports_missing_frontend_assets(monkeypatch: MonkeyPatch) -> None:
    def fail_start(
        data_dir: Path, ui_port: LocalPort, mcp_port: LocalPort, access_log_enabled: bool, binding: LocalBinding,
    ) -> None:
        raise ValueError("Umbod frontend build is missing")

    monkeypatch.setattr(local, "run_local_server", fail_start)

    result = CliRunner().invoke(app, ["local", "serve"])

    assert result.exit_code == 1
    assert "Umbod frontend build is missing" in result.output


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


@pytest.mark.parametrize(("setting", "enabled"), [(None, True), ("true", True), ("false", False)])
def test_local_server_passes_the_filesystem_setting_to_the_frontend(
    tmp_path: Path, monkeypatch: MonkeyPatch, setting: str | None, enabled: bool,
) -> None:
    frontends: list[dict[str, object]] = []

    @contextmanager
    def reserve(ui_port: LocalPort, mcp_port: LocalPort, binding: LocalBinding) -> Iterator[SimpleNamespace]:
        yield SimpleNamespace(ui_port=ui_port.preferred, mcp_port=mcp_port.preferred)

    async def serve(
        settings: object, sockets: object, configure_frontend: partial[None], announce_ready: Callable[[], None],
    ) -> None:
        frontends.append(dict(configure_frontend.keywords))

    if setting is None:
        monkeypatch.delenv("UMBOD_FILESYSTEM_ENABLED", raising=False)
    else:
        monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", setting)
    monkeypatch.setattr(local, "reserve_local_sockets", reserve)
    monkeypatch.setattr("umbod.hosting.frontend.validate_frontend_assets", lambda: tmp_path)
    monkeypatch.setattr("umbod.hosting.local_runtime.serve_local_runtime", serve)
    monkeypatch.setattr("umbod.logging.configure_server_logging", lambda *arguments: None)

    local.run_local_server(
        tmp_path / "state", LocalPort(28000, False), LocalPort(28001, False), False, LocalBinding.LOOPBACK,
    )

    assert [frontend["filesystem_enabled"] for frontend in frontends] == [enabled]
