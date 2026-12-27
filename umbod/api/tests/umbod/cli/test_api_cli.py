from unittest.mock import Mock

import pytest
from pytest import MonkeyPatch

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
    run.assert_called_once_with(settings, "127.0.0.1", expected_port, False)
