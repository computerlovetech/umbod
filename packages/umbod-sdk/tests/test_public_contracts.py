import subprocess
import sys
from importlib import import_module
from importlib.metadata import EntryPoint, distribution
from pathlib import Path
from types import ModuleType
from zipfile import ZipFile

import pytest
from pydantic import ConfigDict, Field

from umbod_sdk.connectors import ConfigurationCheckResult, Connector, discovery
from umbod_sdk.connectors.proxies import Model


class ConnectorConfiguration(Model):
    model_config = ConfigDict(extra="forbid")

    endpoint: str = Field(description="Connector endpoint.")


def _connector(connector_id: str = "sample") -> Connector:
    connector = Connector(
        id=connector_id,
        name="Sample",
        description="Sample connector.",
        capability_description="Read sample records.",
        configuration=ConnectorConfiguration,
    )

    @connector.configuration_check
    def check_configuration(configuration: ConnectorConfiguration) -> ConfigurationCheckResult:
        return ConfigurationCheckResult.valid()

    @connector.tool(description="Read a sample record.")
    def read_record(
        record_id: str = Field(description="Record identifier."),
    ) -> dict[str, str]:
        return {"record_id": record_id}

    return connector


def test_plugin_api_is_exposed_from_umbod_sdk_namespace() -> None:
    plugin_api = import_module("umbod_sdk.connectors.plugin_api")

    assert plugin_api.Connector is Connector


def test_wheel_contains_connector_authoring_skill(tmp_path: Path) -> None:
    package_root = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=package_root,
        check=True,
    )
    wheel = next(tmp_path.glob("*.whl"))

    with ZipFile(wheel) as archive:
        skill_files = {
            name for name in archive.namelist()
            if name.startswith("umbod_sdk/skills/draft-agent-connector/")
        }

    assert skill_files == {
        "umbod_sdk/skills/draft-agent-connector/SKILL.md",
        "umbod_sdk/skills/draft-agent-connector/references/portable-connector.md",
        "umbod_sdk/skills/draft-agent-connector/references/portable-http.md",
        "umbod_sdk/skills/draft-agent-connector/references/portable-errors.md",
        "umbod_sdk/skills/draft-agent-connector/references/portable-testing.md",
        "umbod_sdk/skills/draft-agent-connector/references/portable-examples.md",
        "umbod_sdk/skills/draft-agent-connector/references/trusted-plugin.md",
    }


def test_distribution_does_not_expose_legacy_connectors_namespace() -> None:
    installed_files = distribution("umbod-sdk").files or []

    assert not any(str(installed_file).startswith("connectors/") for installed_file in installed_files)


def test_connector_registration_uses_sdk_owned_contracts() -> None:
    registration = _connector().registration()

    assert registration["capability_description"] == "Read sample records."
    tool_description = registration["tool_descriptions"][0]
    assert tool_description["operation_name"] == "read_record"
    assert tool_description["output_schema_status"] == "absent"


def test_discovery_index_rejects_duplicate_connector_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = ModuleType("duplicate_connectors")
    monkeypatch.setattr(module, "first", _connector(), raising=False)
    monkeypatch.setattr(module, "second", _connector(), raising=False)
    monkeypatch.setitem(sys.modules, module.__name__, module)

    def sample_entry_points(*, group: str) -> tuple[EntryPoint, ...]:
        return tuple(
            EntryPoint(name=name, value=f"{module.__name__}:{name}", group=group)
            for name in ("first", "second")
        )

    monkeypatch.setattr(discovery, "entry_points", sample_entry_points)
    monkeypatch.setenv(discovery.CONNECTOR_PLUGIN_DIR_ENVIRONMENT_VARIABLE, str(tmp_path))
    with pytest.raises(ValueError, match="duplicate connector id: sample"):
        discovery.load_connector_plugins(include_diagnostics=True)
