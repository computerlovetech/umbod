import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from umbod_sdk.cli import app
from umbod_sdk.connector_init import InitRequest, create_initializer


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "1"\ndependencies = ["umbod-sdk>=0.1"]\n'
        '[build-system]\nbuild-backend = "hatchling.build"\nrequires = ["hatchling"]\n'
    )
    initializer = create_initializer()
    initializer.apply(initializer.plan(InitRequest(str(tmp_path), "example", "example")))
    (tmp_path / "uv.lock").write_text("original")
    return tmp_path


def _check(project: Path) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["connectors", "check", "--project", str(project)], catch_exceptions=False)
    return result.exit_code, result.output


def test_check_defaults_to_current_directory_and_does_not_modify_project(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(project)
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    result = CliRunner().invoke(app, ["connectors", "check"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert "Static project structure passed for example" in result.output
    assert "installed SDK; image not verified" in result.output
    assert "Activation and live connectivity were not checked" in result.output
    assert {path: path.read_bytes() for path in project.rglob("*") if path.is_file()} == before


def test_explicit_project_does_not_import_or_run_hooks(project: Path) -> None:
    sentinel = project / "executed"
    source = f"from pathlib import Path\nPath({str(sentinel)!r}).touch()"
    (project / "src/example/connector.py").write_text(source)
    (project / "hatch_build.py").write_text(source)
    paths = list(sys.path)
    assert _check(project)[0] == 0
    with (project / "pyproject.toml").open("a") as stream:
        stream.write("\n[tool.hatch.build.hooks.custom]\n")
    assert _check(project)[0] == 1
    assert not sentinel.exists()
    assert sys.path == paths


@pytest.mark.parametrize("raw,expected", [
    (b"\xff", "UTF-8"),
    (b"[project\n", "malformed TOML"),
    (b'[project.entry-points."umbod.connectors"]\n', "Entry points"),
])
def test_invalid_file_without_traceback(project: Path, raw: bytes, expected: str) -> None:
    (project / "pyproject.toml").write_bytes(raw)
    code, output = _check(project)
    assert code == 1
    assert expected in output
    assert "Traceback" not in output


@pytest.mark.parametrize("path", ["pyproject.toml", "umbod-sources.json", "src/example/connector.py"])
@pytest.mark.parametrize("failure", ["missing", "symlink", "hardlink"])
def test_missing_or_linked_file_is_refused(project: Path, path: str, failure: str) -> None:
    target = project / path
    replacement = project / "replacement"
    target.rename(replacement)
    if failure == "symlink":
        target.symlink_to(replacement)
    if failure == "hardlink":
        target.hardlink_to(replacement)
    code, output = _check(project)
    assert code == 1
    assert target.name in output


def test_undeclared_files_are_rejected(project: Path) -> None:
    (project / "src/example/hidden.txt").write_text("not in descriptor")
    code, output = _check(project)
    assert code == 1
    assert "Undeclared" in output


def test_permission_failure_without_relying_on_os_user(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = os.open

    def deny_read(path: str, flags: int, *args: int, **kwargs: int) -> int:
        if path == "pyproject.toml":
            raise PermissionError("access denied")
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny_read)
    code, output = _check(project)
    assert code == 1
    assert "access denied" in output
    assert str(project) in output
