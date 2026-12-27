import subprocess
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path
from typing import Any, get_type_hints
from zipfile import ZipFile

import pytest
from pydantic import BaseModel

from umbod_sdk.connectors import ConfigurationCheckResult, Connector, declaration
from umbod_sdk.connectors.types import ConnectorOptions


REMOVED_MODULES = (
    "plugin_api", "discovery", "proxies", "output_schema",
    "api.definition", "api.registration", "api.parameters",
)


@pytest.mark.parametrize("module", REMOVED_MODULES)
def test_removed_connector_contracts_are_not_importable(module: str) -> None:
    assert find_spec(f"umbod_sdk.connectors.{module}") is None


def test_connector_imports_resolve_to_one_declaration_class() -> None:
    assert Connector is declaration.Connector
    assert ConfigurationCheckResult is declaration.ConfigurationCheckResult


def test_connector_configuration_and_projection_types_resolve_at_runtime() -> None:
    assert get_type_hints(Connector.__init__)["configuration"] == dict[str, Any]
    assert get_type_hints(Connector.manifest)["return"] == dict[str, Any]
    assert set(get_type_hints(ConnectorOptions)) == {"http_targets", "http_operations", "connection_test"}


@pytest.mark.parametrize("configuration", [BaseModel, None, [], "schema"])
def test_connector_rejects_non_schema_configuration(configuration: Any) -> None:
    with pytest.raises(ValueError, match="explicit JSON Schema configuration"):
        Connector(
            id="sample", name="Sample", description="Sample connector.",
            capability_description="Read sample records.", configuration=configuration,
        )


def test_wheel_contains_connector_authoring_skill(tmp_path: Path) -> None:
    package_root = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=package_root,
        check=True,
    )
    wheel = next(tmp_path.glob("*.whl"))

    with ZipFile(wheel) as archive:
        for module in REMOVED_MODULES:
            assert f"umbod_sdk/connectors/{module.replace('.', '/')}.py" not in archive.namelist()
        skill_files = {
            name for name in archive.namelist()
            if name.startswith("umbod_sdk/skills/draft-agent-connector/")
        }

    assert skill_files == {
        "umbod_sdk/skills/draft-agent-connector/SKILL.md",
        "umbod_sdk/skills/draft-agent-connector/references/sdk-connector.md",
        "umbod_sdk/skills/draft-agent-connector/references/sdk-http.md",
        "umbod_sdk/skills/draft-agent-connector/references/sdk-errors.md",
        "umbod_sdk/skills/draft-agent-connector/references/sdk-testing.md",
        "umbod_sdk/skills/draft-agent-connector/references/sdk-examples.md",
        "umbod_sdk/skills/draft-agent-connector/references/packaged-source.md",
    }


def test_distribution_does_not_expose_legacy_connectors_namespace() -> None:
    installed_files = distribution("umbod-sdk").files or []

    assert not any(str(installed_file).startswith("connectors/") for installed_file in installed_files)


def test_connector_manifest_uses_sdk_owned_contracts() -> None:
    connector = Connector(
        id="sample", name="Sample", description="Sample connector.",
        capability_description="Read sample records.", configuration={},
    )

    @connector.configuration_check
    def check_configuration(configuration: dict[str, str]) -> ConfigurationCheckResult:
        return ConfigurationCheckResult.valid()

    @connector.tool(description="Read a sample record.", parameters={"record_id": "Record identifier."})
    def read_record(record_id: str) -> dict[str, str]:
        return {"record_id": record_id}

    manifest = connector.manifest()
    assert manifest["capability_description"] == "Read sample records."
    assert check_configuration(configuration={}).valid is True
    tool, = manifest["tools"]
    assert tool["operation_name"] == "read_record"
    assert tool["input_schema"]["required"] == ["record_id"]
    assert tool["input_schema"]["properties"]["record_id"]["description"] == "Record identifier."
    assert "output_schema" not in tool
