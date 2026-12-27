import json
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.support.connector_sources import write_record
from umbod.cli.main import app
from umbod.core.connectors.sdk.source import make_source, source_digest


@pytest.fixture
def package(tmp_path: Path) -> Path:
    root = tmp_path.resolve()
    info = root / "example-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: example\nVersion: 1.0\nRequires-Dist: umbod-sdk>=0.1.0\n")
    (info / "entry_points.txt").write_text("[umbod.connectors]\nlegacy = greeter:load\n")
    declarations = []
    fixture = Path(__file__).parents[1] / "infrastructure/sdk_connectors/fixtures/hallo_world.py"
    entry = 'print("guest-private")\n' + fixture.read_text()
    for name in ("greeter", "farewell"):
        directory = root / name
        directory.mkdir()
        (directory / "__init__.py").write_text(
            f"from pathlib import Path\nPath({str(root / 'imported')!r}).touch()\nraise RuntimeError('legacy-private')\n"
        )
        (directory / "connector.py").write_text(entry.replace('id="hallo_world"', f'id="{name}"'))
        (directory / "message.txt").write_bytes(b"asset-private\r\n")
        declarations.append({"directory": name, "files": ["connector.py", "message.txt"]})
    (info / "extra_metadata").mkdir()
    (info / "extra_metadata/umbod-sources.json").write_text(json.dumps({"version": 1, "connectors": declarations}))
    write_record(info)
    return info


def _arguments(info: Path) -> list[str]:
    return ["connectors", "validate-sources", "--dist-info", str(info)]


def test_removed_validation_command_cannot_import_connector_code(package: Path) -> None:
    before = sys.path.copy()
    result = CliRunner().invoke(app, ["connectors", "validate", "--plugin-path", str(package.parent)])

    assert result.exit_code == 2
    assert sys.path == before
    assert not (package.parent / "imported").exists()


def test_installed_cli_validates_only_declared_sources_in_monty(package: Path) -> None:
    result = subprocess.run(
        [str(Path(sys.executable).with_name("umbod")), *_arguments(package)],
        capture_output=True, text=True, timeout=40, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not (package.parent / "imported").exists()
    assert "private" not in result.stdout + result.stderr
    for name in ("greeter", "farewell"):
        entry = (package.parent / name / "connector.py").read_text()
        digest = source_digest(make_source(entry, {"message.txt": "asset-private\r\n"})).hex()
        assert f"{name} sha256={digest} profile=sdk-monty-" in result.stdout
    assert result.stdout.count("manifest_version=2 outcome=valid diagnostics=none") == 2


def test_duplicate_ids_fail_without_loading_plugins_or_changing_import_paths(package: Path) -> None:
    entry = (package.parent / "greeter/connector.py").read_bytes()
    (package.parent / "farewell/connector.py").write_bytes(entry)
    write_record(package)
    before = sys.path.copy()
    result = CliRunner().invoke(app, _arguments(package))
    assert sys.path == before
    assert not (package.parent / "imported").exists()
    assert result.exit_code == 1
    assert result.output.count("outcome=invalid diagnostics=duplicate_connector_id") == 2


def test_unsupported_managed_metadata_is_rejected_after_offline_validation(package: Path) -> None:
    entry = package.parent / "greeter/connector.py"
    entry.write_text(entry.read_text().replace("Hallo World", "x" * 121))
    write_record(package)
    result = CliRunner().invoke(app, _arguments(package))
    assert result.exit_code == 1
    assert "manifest_version=2 outcome=invalid diagnostics=unsupported_manifest" in result.output
    assert "outcome=valid" in result.output


def test_invalid_guest_reports_only_safe_codes_and_validates_other_sources(package: Path) -> None:
    (package.parent / "greeter/connector.py").write_text('raise RuntimeError("guest-private")')
    write_record(package)
    result = CliRunner().invoke(app, _arguments(package))
    assert result.exit_code == 1
    assert "outcome=invalid diagnostics=initialization_error" in result.output
    assert "outcome=valid" in result.output
    assert "private" not in result.output


def test_malformed_package_fails_before_any_guest_validation(package: Path) -> None:
    (package.parent / "farewell/message.txt").write_bytes(b"asset-private\xff")
    result = CliRunner().invoke(app, _arguments(package))
    assert result.exit_code == 1
    assert result.output.strip() == "Invalid installed connector sources."


@pytest.mark.parametrize("options", [[], ["--project", ".", "--dist-info", "."], ["--project", ".", "--project", "."]])
def test_exactly_one_location_is_required(options: list[str]) -> None:
    result = CliRunner().invoke(app, ["connectors", "validate-sources", *options])
    assert result.exit_code == 1
    assert "exactly one" in result.output


def test_project_cli_validates_offline_without_running_hooks_or_imports(package: Path) -> None:
    root = package.parent
    (root / "src").mkdir()
    for name in ("greeter", "farewell"):
        (root / name / "__init__.py").rename(root / f"{name}_sentinel.py")
        (root / name).rename(root / "src" / name)
    (package / "extra_metadata/umbod-sources.json").rename(root / "umbod-sources.json")
    project = root / "pyproject.toml"
    project.write_text("""[project]
name = "example"
version = "1.0"
dependencies = ["umbod-sdk>=0.1.0"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/greeter", "src/farewell"]
extra-metadata = { "umbod-sources.json" = "umbod-sources.json" }
""")
    arguments = ["connectors", "validate-sources", "--project", str(root)]
    before = sys.path.copy()
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code == 0, result.output
    assert "scope=project" in result.output and "SDK=" in result.output
    assert result.output.count("outcome=valid") == 2
    assert "private" not in result.output
    (root / "hatch_build.py").write_text((root / "greeter_sentinel.py").read_text())
    project.write_text(project.read_text() + "\n[tool.hatch.build.hooks.custom]\n")
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code == 1
    assert result.output.strip() == "Invalid project connector sources."
    assert sys.path == before
    assert not (root / "imported").exists()
