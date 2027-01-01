from typing import Any
from unittest.mock import Mock

from pytest import MonkeyPatch, fixture, raises
from typer import Exit

from umbod.cli.mcp import ServeCommand


@fixture(autouse=True)
def isolated_operator_environment(monkeypatch: MonkeyPatch, _isolated_cli_environment: None) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "mcp-cli-test-root-secret")
    monkeypatch.setenv("UMBOD_PROFILE", "local")
    monkeypatch.delenv("UMBOD_AUTH", raising=False)


def _run(
    monkeypatch: MonkeyPatch, configured_port: int, cli_port: int | None = None
) -> dict[str, Any]:
    invocation: dict[str, Any] = {}
    monkeypatch.setenv("UMBOD_MCP_PORT", str(configured_port))

    def record_server_invocation(*args: object, **kwargs: object) -> None:
        invocation.update({"args": args, **kwargs})

    monkeypatch.setattr("umbod.cli.mcp.run_mcp_server", record_server_invocation)

    ServeCommand()(host="0.0.0.0", port=cli_port, reload=False)
    return invocation


def test_serve_preserves_explicit_cli_port(monkeypatch: MonkeyPatch) -> None:
    invocation = _run(monkeypatch, configured_port=9100, cli_port=9200)

    assert invocation["port"] == 9200


def test_serve_starts_the_mcp_application(monkeypatch: MonkeyPatch) -> None:
    invocation = _run(monkeypatch, configured_port=9100)

    assert invocation["port"] == 9100
    assert invocation["args"][0].mcp.port == 9100
    assert invocation["host"] == "0.0.0.0"
    assert invocation["reload"] is False


def test_serve_rejects_cli_port_colliding_with_admin_listener(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_MCP_ADMINISTRATOR_HOSTING", "separate")
    invocation = Mock()
    monkeypatch.setattr("umbod.cli.mcp.run_mcp_server", invocation)
    with raises(Exit):
        ServeCommand()(host="127.0.0.1", port=8013, reload=False)
    invocation.assert_not_called()
