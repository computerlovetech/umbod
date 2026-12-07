import sys
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from umbod_sdk.connectors import Connector
from umbod_sdk.connectors.api.definition import ConnectorDefinition
from umbod_sdk.connectors.proxies import Model

from umbod.cli import connectors
from umbod.cli.main import app


class ConnectorConfiguration(Model):
    label: str


class FakeDistribution:
    def __init__(self, name: str, requirements: list[str]) -> None:
        self.metadata = {"Name": name}
        self.requires = requirements


class FakePlugin:
    def __init__(self, connector_id: str) -> None:
        self.connector_id = connector_id
        self.registration_calls = 0

    def definition(self) -> ConnectorDefinition:
        connector = Connector(
            id=self.connector_id,
            name="Validation Connector",
            description="Connector for structural deployment validation.",
            capability_description=(
                "Validate connector metadata without executing connector operations."
            ),
            configuration=ConnectorConfiguration,
        )

        @connector.configuration_check
        def check_configuration(configuration: ConnectorConfiguration) -> bool:
            raise AssertionError(
                "configuration checks/tools must not run during structural validation"
            )

        @connector.tool(description="Validate connector metadata without executing operations.")
        def validate_metadata(configuration: ConnectorConfiguration) -> str:
            raise AssertionError(
                "configuration checks/tools must not run during structural validation"
            )

        return connector.definition()

    def registration(self) -> dict[str, Any]:
        self.registration_calls += 1
        raise AssertionError("registration must not run during deployment validation")


class FakeEntryPoint:
    def __init__(self, distribution: FakeDistribution, plugin: FakePlugin) -> None:
        self.dist = distribution
        self.plugin = plugin

    def load(self) -> FakePlugin:
        return self.plugin


def _configure_metadata(
    monkeypatch: pytest.MonkeyPatch,
    requirements: list[str],
    plugins: list[FakePlugin],
) -> None:
    distribution = FakeDistribution("example-plugins", requirements)
    entry_point_values = [FakeEntryPoint(distribution, plugin) for plugin in plugins]
    monkeypatch.setattr(connectors, "entry_points", lambda **kwargs: entry_point_values)
    monkeypatch.setattr(connectors, "version", {"umbod-sdk": "0.1.0"}.__getitem__)


def test_validate_accepts_compatible_structurally_valid_plugins_without_registration(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin = FakePlugin("valid")
    _configure_metadata(
        monkeypatch,
        ["umbod-sdk>=0.1,<0.2"],
        [plugin],
    )

    connectors.ValidateCommand()(plugin_path=None)

    assert plugin.registration_calls == 0
    output = capsys.readouterr().out
    assert "Connector plugins valid: 1 loaded." in output
    assert f"Validation environment: Python {sys.version.split()[0]}; SDK umbod-sdk 0.1.0; interpreter {sys.executable}" in output
    assert "Structural validation only in this environment; other runtimes, credentials, and live services were not verified." in output


@pytest.mark.parametrize("plugin_exit_code", [0, 7])
def test_validate_reports_failure_when_plugin_exits_before_validation(
    monkeypatch: pytest.MonkeyPatch, plugin_exit_code: int,
) -> None:
    def exit_during_load(entry_point: FakeEntryPoint) -> FakePlugin:
        raise typer.Exit(code=plugin_exit_code)

    _configure_metadata(monkeypatch, ["umbod-sdk>=0.1,<0.2"], [FakePlugin("exits")])
    monkeypatch.setattr(FakeEntryPoint, "load", exit_during_load)

    result = CliRunner().invoke(app, ["connectors", "validate"])

    assert result.exit_code == 1
    assert "Connector plugin validation failed: plugin code exited before validation completed." in result.stderr
    assert "Connector plugins valid" not in result.output


def test_validate_rejects_incompatible_sdk_requirement(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _configure_metadata(
        monkeypatch,
        ["umbod-sdk>=0.2,<0.3"],
        [FakePlugin("invalid")],
    )

    with pytest.raises(typer.Exit) as raised:
        connectors.ValidateCommand()(plugin_path=None)

    assert raised.value.exit_code == 1
    assert "installed SDK is 0.1.0" in capsys.readouterr().err


def test_validate_rejects_duplicate_connector_ids(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _configure_metadata(
        monkeypatch,
        ["umbod-sdk>=0.1,<0.2"],
        [FakePlugin("duplicate"), FakePlugin("duplicate")],
    )

    with pytest.raises(typer.Exit) as raised:
        connectors.ValidateCommand()(plugin_path=None)

    assert raised.value.exit_code == 1
    assert "duplicate connector id: duplicate" in capsys.readouterr().err


def test_validate_rejects_bundled_connector_sdk_package(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_path = tmp_path / "plugins"
    (plugin_path / "umbod_sdk").mkdir(parents=True)

    with pytest.raises(typer.Exit) as raised:
        connectors.ValidateCommand()(plugin_path=plugin_path)

    assert raised.value.exit_code == 1
    assert "must not contain the connector SDK package" in capsys.readouterr().err


def test_validate_rejects_bundled_connector_sdk_metadata(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    metadata = tmp_path / "umbod_sdk-0.1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: umbod-sdk\nVersion: 0.1.0\n")

    with pytest.raises(typer.Exit) as raised:
        connectors.ValidateCommand()(plugin_path=tmp_path)

    assert raised.value.exit_code == 1
    assert "must not contain connector SDK metadata" in capsys.readouterr().err
