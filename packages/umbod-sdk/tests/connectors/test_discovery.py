import sys
from importlib.metadata import EntryPoint
from pathlib import Path
from types import ModuleType

import pytest

from umbod_sdk.connectors import discovery
from umbod_sdk.connectors.api.definition import ConnectorDefinition
from umbod_sdk.connectors.types import ConnectorRegistration


class _EntryPointPlugin:
    def definition(self) -> ConnectorDefinition:
        raise NotImplementedError

    def registration(self) -> ConnectorRegistration:
        return {"id": "valid_entry_point"}


class _ThirdPartyError(Exception):
    def __str__(self) -> str:
        raise RuntimeError("exception formatting is also broken")


def _broken_factory() -> _EntryPointPlugin:
    raise _ThirdPartyError("secret entry point token")


def _valid_factory() -> _EntryPointPlugin:
    return _EntryPointPlugin()


def test_entry_point_factory_failure_returns_safe_diagnostic_and_keeps_discovering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = discovery.CONNECTOR_PLUGIN_ENTRY_POINT_GROUP
    broken = EntryPoint(name="broken", value="sample_plugins:broken", group=group)
    valid = EntryPoint(name="valid", value="sample_plugins:valid", group=group)
    module = ModuleType("sample_plugins")
    monkeypatch.setattr(module, "broken", _broken_factory, raising=False)
    monkeypatch.setattr(module, "valid", _valid_factory, raising=False)
    monkeypatch.setitem(sys.modules, module.__name__, module)

    def sample_entry_points(*, group: str) -> tuple[EntryPoint, ...]:
        if group == discovery.CONNECTOR_PLUGIN_ENTRY_POINT_GROUP:
            return broken, valid
        return ()

    monkeypatch.setattr(discovery, "entry_points", sample_entry_points)
    monkeypatch.setenv(discovery.CONNECTOR_PLUGIN_DIR_ENVIRONMENT_VARIABLE, str(tmp_path))

    result = discovery.load_connector_plugins(include_diagnostics=True)

    assert [plugin.registration()["id"] for plugin in result.plugins] == ["valid_entry_point"]
    assert result.diagnostics == [
        discovery.ConnectorPluginDiagnostic(
            source=str(broken), message="Connector plugin load failed."
        )
    ]


def test_folder_import_failure_returns_safe_diagnostic_and_keeps_discovering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "broken.py"
    broken.write_text('raise RuntimeError("secret folder token")', encoding="utf-8")
    (tmp_path / "valid.py").write_text(
        "class Plugin:\n"
        "    def definition(self) -> object:\n"
        "        raise NotImplementedError\n"
        "    def registration(self) -> dict[str, str]:\n"
        '        return {"id": "valid_folder"}\n'
        "plugin = Plugin()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(discovery, "entry_points", _no_entry_points)
    monkeypatch.setenv(discovery.CONNECTOR_PLUGIN_DIR_ENVIRONMENT_VARIABLE, str(tmp_path))

    result = discovery.load_connector_plugins(include_diagnostics=True)

    assert [plugin.registration()["id"] for plugin in result.plugins] == ["valid_folder"]
    assert result.diagnostics == [
        discovery.ConnectorPluginDiagnostic(
            source=str(broken), message="Connector plugin load failed."
        )
    ]


def test_folder_import_interrupt_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "interrupted.py").write_text("raise KeyboardInterrupt", encoding="utf-8")
    monkeypatch.setattr(discovery, "entry_points", _no_entry_points)
    monkeypatch.setenv(discovery.CONNECTOR_PLUGIN_DIR_ENVIRONMENT_VARIABLE, str(tmp_path))

    with pytest.raises(KeyboardInterrupt):
        discovery.load_connector_plugins(include_diagnostics=True)


def _no_entry_points(*, group: str) -> tuple[EntryPoint, ...]:
    return ()
