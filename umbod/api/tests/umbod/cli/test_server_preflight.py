import errno
from pathlib import Path
from typing import Optional
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from umbod.cli import api, mcp
from umbod.cli.main import app
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.hosting.transport.sockets import ListenerBindError


@pytest.mark.parametrize("service,reload,secret,invalid_setting", [
    pytest.param("api", False, None, None, id="api-serve-missing"),
    pytest.param("api", True, "", "UMBOD_REST_PORT", id="api-reload-empty"),
    pytest.param("mcp", False, " \t\n", "UMBOD_MCP_PORT", id="mcp-serve-whitespace"),
    pytest.param("mcp", True, None, "UMBOD_OTLP_ENABLED", id="mcp-reload-missing"),
])
def test_serve_rejects_blank_root_before_logging_or_listener_binding(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    service: str,
    reload: bool,
    secret: Optional[str],
    invalid_setting: Optional[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("UMBOD_ROOT_SECRET", raising=False)
    if secret is not None:
        monkeypatch.setenv("UMBOD_ROOT_SECRET", secret)
    if invalid_setting is not None:
        monkeypatch.setenv(invalid_setting, "invalid")
    module = api if service == "api" else mcp
    run = Mock()
    configure = Mock()
    bind = Mock()
    metrics = Mock()
    if service == "api":
        monkeypatch.setattr(api, "run_api_server", run)
    else:
        monkeypatch.setattr(mcp, "run_mcp_server", run)
    monkeypatch.setattr(module, "configure_server_logging", configure)
    monkeypatch.setattr("socket.socket.bind", bind)
    monkeypatch.setattr("umbod.infrastructure.metrics.rest.http_server.RestMetricsHttpServer.start", metrics)
    monkeypatch.setattr("umbod.infrastructure.metrics.mcp.http_server.McpMetricsHttpServer.start", metrics)
    arguments = [service, "serve", "--reload"] if reload else [service, "serve"]
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code == 1
    assert "UMBOD_ROOT_SECRET is required and must not be blank" in result.stderr
    assert "Traceback" not in result.output
    assert "running" not in result.output.lower()
    run.assert_not_called()
    configure.assert_not_called()
    bind.assert_not_called()
    metrics.assert_not_called()


@pytest.mark.parametrize("service,port_setting", [("api", "UMBOD_REST_PORT"), ("mcp", "UMBOD_MCP_PORT")])
def test_valid_root_reports_unrelated_port_error_without_disclosing_root_or_binding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, service: str, port_setting: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "private-cli-validation-test-root")
    monkeypatch.setenv(port_setting, "invalid")
    run = Mock()
    bind = Mock()
    if service == "api":
        monkeypatch.setattr(api, "run_api_server", run)
    else:
        monkeypatch.setattr(mcp, "run_mcp_server", run)
    monkeypatch.setattr("socket.socket.bind", bind)
    result = CliRunner().invoke(app, [service, "serve", "--reload"])
    assert result.exit_code == 1
    assert port_setting in result.stderr
    assert "private-cli-validation-test-root" not in result.output
    assert "UMBOD_ROOT_SECRET is required" not in result.output
    assert "Traceback" not in result.output
    run.assert_not_called()
    bind.assert_not_called()


@pytest.mark.parametrize("service", ["api", "mcp"])
@pytest.mark.parametrize("backend,required", [
    ("sqlite", "UMBOD_CONNECTOR_STORE=postgresql"),
    ("postgresql", "UMBOD_FILESYSTEM_CONTENT_BACKEND=s3"),
])
def test_cluster_without_shared_storage_fails_before_binding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, service: str, backend: str, required: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UMBOD_DEPLOYMENT_MODE", "cluster")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", backend)
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN", "dbname=umbod")
    monkeypatch.setenv("UMBOD_FILESYSTEM_CONTENT_BACKEND", "local")
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "private-cli-validation-test-root")
    run = Mock()
    monkeypatch.setattr(f"umbod.cli.{service}.run_{service}_server", run)
    result = CliRunner().invoke(app, [service, "serve"])
    assert result.exit_code == 1
    assert f"requires {required}" in result.stderr
    assert "private-cli-validation-test-root" not in result.output
    run.assert_not_called()


@pytest.mark.parametrize("service", ["api", "mcp"])
def test_serve_reports_safe_persistence_startup_diagnosis(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, service: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "private-cli-validation-test-root")
    monkeypatch.setattr(f"umbod.cli.{service}.configure_server_logging", Mock())
    monkeypatch.setattr(
        f"umbod.cli.{service}.run_{service}_server",
        Mock(side_effect=PersistenceStartupError("PostgreSQL application schema is incompatible")),
    )
    result = CliRunner().invoke(app, [service, "serve"])
    assert result.exit_code == 1
    assert "PostgreSQL application schema is incompatible" in result.stderr
    assert "Traceback" not in result.output


@pytest.mark.parametrize("service,listener,option", [
    ("api", "api", "--port or UMBOD_REST_PORT"),
    ("api", "collector", "UMBOD_OTLP_PORT"),
    ("mcp", "mcp", "--port or UMBOD_MCP_PORT"),
    ("mcp", "administrator-mcp", "UMBOD_MCP_ADMINISTRATOR_PORT"),
])
def test_serve_reports_binding_failure_for_the_affected_listener(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, service: str, listener: str, option: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "private-cli-validation-test-root")
    monkeypatch.setattr(f"umbod.cli.{service}.configure_server_logging", Mock())
    monkeypatch.setattr(
        f"umbod.cli.{service}.run_{service}_server",
        Mock(side_effect=ListenerBindError(listener, "127.0.0.1", 9800, OSError(errno.EADDRINUSE, "busy"))),
    )

    result = CliRunner().invoke(app, [service, "serve"])

    assert result.exit_code == 1
    assert f"Cannot bind the {listener} listener at 127.0.0.1:9800: address already in use." in result.stderr
    assert f"choose another with {option}" in result.stderr
    assert isinstance(result.exception, SystemExit)


@pytest.mark.parametrize("profile,command", [
    ("local", ["config", "validate"]),
    ("local", ["api", "serve"]),
    ("production", ["mcp", "serve"]),
])
def test_retired_auth_reports_migration_before_listening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, profile: str, command: list[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "private-cli-validation-test-root")
    monkeypatch.setenv("UMBOD_PROFILE", profile)
    monkeypatch.setenv("UMBOD_AUTH", "dev")
    bind = Mock()
    monkeypatch.setattr("socket.socket.bind", bind)

    result = CliRunner().invoke(app, command)

    assert result.exit_code == 1
    assert "Omit UMBOD_AUTH for Local or configure auth0, entra or google for Production" in result.stderr
    bind.assert_not_called()


def test_config_validate_remains_available_without_local_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("UMBOD_ROOT_SECRET", raising=False)
    monkeypatch.setenv("UMBOD_PROFILE", "local")
    monkeypatch.delenv("UMBOD_AUTH", raising=False)
    result = CliRunner().invoke(app, ["config", "validate"])
    assert result.exit_code == 0, result.output
