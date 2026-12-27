import json
from importlib import import_module
from pathlib import Path

import pytest
from typer.testing import CliRunner

from umbod_sdk.cli import app
from umbod_sdk.connector_checks.compatibility import ReleaseMetadataError, ReleaseRequest, SdkVersion
from umbod_sdk.connector_init import InitRequest, create_initializer
from umbod_sdk.connector_sources.compatibility import validate_dependencies
from umbod_sdk.connector_sources.descriptor import parse_descriptor
from umbod_sdk.connector_sources.project import validate_project_metadata


class MemoryReleaseReader:
    def __init__(self, versions: dict[str, SdkVersion]) -> None:
        self.versions = versions

    def read(self, request: ReleaseRequest) -> SdkVersion:
        if request.release not in self.versions:
            raise ReleaseMetadataError("no SDK version metadata")
        return self.versions[request.release]


def _metadata(requirements: list[str]) -> str:
    return (
        '[project]\nname = "sample"\nversion = "1"\ndependencies = ' + json.dumps(requirements) + '\n'
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
    )


@pytest.mark.parametrize(
    ("requirement", "version", "compatible"),
    [
        ("umbod-sdk>=0.1.0,<0.2.0", "0.1.5", True),
        ("umbod-sdk>=0.1.0,<0.2.0", "0.2.0", False),
        ("umbod-sdk>=0.1.0,<0.2.0", "0.0.9", False),
        ("UMBOD_SDK>=0.1.1b1,<0.2.0", "0.1.1b2", True),
        ("umbod-sdk>=0.1.1", "0.1.1b2", False),
        ("umbod-sdk>=0.1.0,<0.2.0", "0.1.1b1", True),
        ("umbod-sdk==0.1.1b2", "0.1.1b3", False),
    ],
)
def test_declared_sdk_range_acceptance(requirement: str, version: str, compatible: bool) -> None:
    if compatible:
        validate_dependencies([requirement], version)
    else:
        with pytest.raises(ValueError, match="does not accept"):
            validate_dependencies([requirement], version)


@pytest.mark.parametrize(
    ("requirements", "message"),
    [
        ([], "exactly one"),
        (["httpx>=0.1"], "exactly one"),
        (["umbod>=0.1"], "exactly one"),
        (["umbod-sdk>=0.1", "UMBOD_SDK<1"], "exactly one"),
        (["umbod-sdk"], "specifier"),
        (["umbod-sdk @ https://example.com/sdk.whl"], "direct URL"),
        (["umbod-sdk>=0.1; python_version >= '3.14'"], "conditional"),
        (["not a requirement ???"], "Malformed dependency"),
        (["umbod-sdk>=0.1", "httpx>=0.1"], "exactly one"),
        (["umbod-sdk[extra]>=0.1"], "extras"),
    ],
)
def test_unsupported_dependency_declarations_fail(requirements: list[str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_dependencies(requirements, "0.1.0")


def _validate(text: str) -> None:
    declarations = parse_descriptor(b'{"version":1,"connectors":[{"directory":"sample","files":["connector.py"]}]}')
    validate_project_metadata(text.encode(), declarations, "0.1.0")


@pytest.mark.parametrize("dynamic", ['["dependencies"]', '"dependencies"', '[1]'])
def test_dynamic_or_malformed_dependency_metadata_fails(dynamic: str) -> None:
    text = _metadata(["umbod-sdk>=0.1"]).replace("[project]\n", f"[project]\ndynamic = {dynamic}\n")
    with pytest.raises(ValueError, match="dynamic"):
        _validate(text)


@pytest.mark.parametrize("value", ['"umbod-sdk>=0.1"', '[1]', '{}'])
def test_dependency_list_must_contain_strings(value: str) -> None:
    text = _metadata([]).replace("dependencies = []", f"dependencies = {value}")
    with pytest.raises(ValueError, match="static list"):
        _validate(text)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(_metadata(["umbod-sdk>=0.1,<0.2"]))
    (tmp_path / "uv.lock").write_text("preserve lock")
    initializer = create_initializer()
    initializer.apply(initializer.plan(InitRequest(str(tmp_path), "sample", "sample")))
    (tmp_path / "src/sample/connector.py").write_text('raise RuntimeError("must not import")')
    return tmp_path


def test_explicit_sdk_cli_is_read_only_and_offline(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cli = import_module("umbod_sdk.connector_checks.cli")

    def reject_network() -> None:
        pytest.fail("Offline check accessed release metadata")

    monkeypatch.setattr(cli, "create_release_reader", reject_network)
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    result = CliRunner().invoke(app, ["connectors", "check", "--project", str(project), "--sdk-version", "0.1.5"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert "image not verified" in result.output
    assert "offline host validation" in result.output
    assert {path: path.read_bytes() for path in project.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("version", ["0.2.0", "latest", ""])
def test_bad_sdk_cli_target_fails_without_traceback(project: Path, version: str) -> None:
    result = CliRunner().invoke(app, ["connectors", "check", "--project", str(project), "--sdk-version", version], catch_exceptions=False)
    assert result.exit_code == 1
    assert "Traceback" not in result.output


def test_cli_target_uses_release_reader(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = MemoryReleaseReader({"0.1.1-beta.1": SdkVersion(version="0.1.1b1")})
    monkeypatch.setattr("umbod_sdk.connector_checks.cli.create_release_reader", lambda: reader)
    result = CliRunner().invoke(app, ["connectors", "check", "--project", str(project), "--target", "0.1.1-beta.1"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert "accepts SDK 0.1.1b1 (published target 0.1.1-beta.1)" in result.output


def test_cli_rejects_conflicting_options(project: Path) -> None:
    result = CliRunner().invoke(app, ["connectors", "check", "--project", str(project), "--target", "0.1.1", "--sdk-version", "0.1.0"])
    assert result.exit_code == 2


def test_cli_missing_release_metadata_does_not_claim_success(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = MemoryReleaseReader({})
    monkeypatch.setattr("umbod_sdk.connector_checks.cli.create_release_reader", lambda: reader)
    result = CliRunner().invoke(app, ["connectors", "check", "--project", str(project), "--target", "0.1.1"], catch_exceptions=False)
    assert result.exit_code == 1
    assert "no SDK version metadata" in result.output
