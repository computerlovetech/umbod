import os
import sys
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic_monty import Monty, MountDir
from typer.testing import CliRunner

from umbod_sdk.cli import app
from umbod_sdk.connector_init import ConnectorInitializer, InitError, InitPlan, InitRequest, create_initializer
from umbod_sdk.connector_init import cli as init_cli
from umbod_sdk.connector_sources.descriptor import parse_descriptor
from umbod_sdk.connectors.sandbox import materialize_sdk

from .test_service import METADATA, REQUEST, MemoryProject

ARGS = ["connectors", "init", "--name", "my-connector", "--directory", "my_package"]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "src/my_package").mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_bytes(METADATA)
    return tmp_path


def _tree(project: Path) -> dict[str, bytes | None]:
    return {
        str(path.relative_to(project)): None if path.is_dir() else path.read_bytes()
        for path in project.rglob("*")
    }


def test_cli_preview_apply_and_extend_without_changes_to_existing_source(project: Path) -> None:
    runner = CliRunner()
    args = [*ARGS, "--project", str(project)]
    (project / "uv.lock").write_bytes(b"locked dependency bytes\n")
    before = _tree(project)
    preview = runner.invoke(app, args)
    assert preview.exit_code == 0, preview.output
    assert "Preview only" in preview.output
    assert "umbod-sources.json" in preview.output
    assert "src/my_package/connector.py" in preview.output
    assert _tree(project) == before
    applied = runner.invoke(app, [*args, "--apply"])
    assert applied.exit_code == 0, applied.output
    assert "Applied connector initialization" in applied.output
    assert (project / "pyproject.toml").read_bytes().startswith(METADATA)
    first = project / "src/my_package/connector.py"
    first.write_bytes(b'raise RuntimeError("never import me")\r\n')
    paths = list(sys.path)
    result = runner.invoke(app, ["connectors", "init", "--name", "another", "--directory", "another", "--project", str(project), "--apply"])
    assert result.exit_code == 0, result.output
    checked = runner.invoke(app, ["connectors", "check", "--project", str(project)])
    assert checked.exit_code == 0, checked.output
    assert "my_package, another" in checked.output
    assert sys.path == paths
    assert first.read_bytes() == b'raise RuntimeError("never import me")\r\n'
    assert (project / "uv.lock").read_bytes() == b"locked dependency bytes\n"
    assert (project / "src/another/connector.py").is_file()
    wheel = tomllib.loads((project / "pyproject.toml").read_text())["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert sorted(wheel["packages"]) == ["src/another", "src/my_package"]
    assert len(parse_descriptor((project / "umbod-sources.json").read_bytes())) == 2


def test_cli_defaults_to_current_project(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ARGS)
    assert result.exit_code == 0, result.output
    assert "Preview only" in result.output
    assert not (project / "src/my_package/connector.py").exists()


def test_cli_refusal_leaves_recursive_tree_unchanged(project: Path) -> None:
    (project / "uv.lock").write_bytes(b"lock\n")
    before = _tree(project)
    result = CliRunner().invoke(app, ["connectors", "init", "--name", "Bad", "--directory", "my_package", "--project", str(project), "--apply"])
    assert result.exit_code == 1
    assert _tree(project) == before


def test_cli_malformed_hatch_table_fails_without_traceback(project: Path) -> None:
    metadata = METADATA.split(b"[tool.hatch.build.targets.wheel]")[0] + b'[tool.hatch.build]\ntargets = "scalar"\n'
    (project / "pyproject.toml").write_bytes(metadata)
    result = CliRunner().invoke(app, [*ARGS, "--project", str(project)])
    assert result.exit_code == 1, result.output
    assert "[tool.hatch.build.targets] must be a table" in result.output
    assert "Traceback" not in result.output


def test_repeated_apply_refuses_without_overwrite(project: Path) -> None:
    args = [*ARGS, "--project", str(project), "--apply"]
    runner = CliRunner()
    assert runner.invoke(app, args).exit_code == 0
    before = _tree(project)
    repeated = runner.invoke(app, args)
    assert repeated.exit_code == 1
    assert _tree(project) == before


def test_cli_apply_error_displays_plan_before_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class DeniedFiles(MemoryProject):
        def commit(self, plan: InitPlan) -> None:
            raise PermissionError("write denied")

    files = DeniedFiles(METADATA)
    monkeypatch.setattr(init_cli, "create_initializer", lambda: ConnectorInitializer(files))
    result = CliRunner().invoke(app, [*ARGS, "--apply"])
    assert result.exit_code == 1
    assert "Planned source" in result.output
    assert "Planned pyproject.toml changes" in result.output
    assert "write denied" in result.output
    assert "Applied connector initialization" not in result.output


def test_generated_public_contract_greets_ada_in_monty(project: Path) -> None:
    initializer = create_initializer()
    plan = initializer.plan(replace(REQUEST, project_directory=str(project)))
    initializer.apply(plan)
    sdk = project / "sdk"
    sdk.mkdir()
    materialize_sdk(sdk)
    with MountDir(host_path=sdk, virtual_path="/sdk", mode="read-only") as mount, Monty() as pool:
        with pool.checkout(limits={"max_feed_duration_secs": 5, "max_memory": 32000000}) as session:
            session.feed_run("import umbod_sdk.connectors.http", mount=mount, cwd="/sdk")
            session.feed_run(plan.source_path.read_text())
            manifest = session.feed_run("connector.manifest()")
            assert manifest["connector_id"] == REQUEST.name
            assert manifest["capability_description"]
            assert manifest["tools"][0]["handler_id"] == "tool:say_hello"
            session.feed_run(
                "async def deny_dispatch(request: dict) -> dict:\n"
                "    raise AssertionError('unexpected HTTP dispatch')\n"
                "context = HttpContext(dispatch=deny_dispatch)"
            )
            assert session.feed_run("(await check_configuration(configuration={}, context=context)).valid") is True
            assert session.feed_run("await say_hello('Ada', configuration={}, context=context)") == "Hello, Ada!"


def test_missing_metadata_is_refused(project: Path) -> None:
    (project / "pyproject.toml").unlink()
    with pytest.raises(InitError, match="pyproject.toml"):
        create_initializer().plan(replace(REQUEST, project_directory=str(project)))


def test_concurrent_metadata_edit_during_creation_is_not_overwritten(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = project / "pyproject.toml"
    original_open = os.open

    def competing_open(path: str, flags: int, *args: int, **kwargs: int) -> int:
        if str(path).startswith(".pyproject.toml."):
            target.write_bytes(METADATA + b"# concurrent\n")
        return original_open(path, flags, *args, **kwargs)

    initializer = create_initializer()
    plan = initializer.plan(replace(REQUEST, project_directory=str(project)))
    monkeypatch.setattr(os, "open", competing_open)
    with pytest.raises(InitError, match="changed during update"):
        initializer.apply(plan)
    assert target.read_bytes() == METADATA + b"# concurrent\n"
    assert plan.source_path.exists()


def test_symlink_swap_before_creation_does_not_write_outside(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = project / "outside"
    outside.mkdir()
    original_open = os.open
    swapped = False

    def swap_open(path: str, flags: int, *args: int, **kwargs: int) -> int:
        nonlocal swapped
        if path == "src" and not swapped:
            swapped = True
            (project / "src").rename(project / "old_src")
            (project / "src").symlink_to(outside, target_is_directory=True)
        return original_open(path, flags, *args, **kwargs)

    initializer = create_initializer()
    plan = initializer.plan(replace(REQUEST, project_directory=str(project)))
    monkeypatch.setattr(os, "open", swap_open)
    with pytest.raises(InitError):
        initializer.apply(plan)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("path", ["pyproject.toml", "umbod-sources.json", "src/my_package/connector.py"])
@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_link_substitution_since_preview_is_refused(project: Path, path: str, link: str) -> None:
    initializer = create_initializer()
    plan = initializer.plan(replace(REQUEST, project_directory=str(project)))
    outside = project / "outside"
    outside.write_bytes(METADATA)
    target = project / path
    target.unlink(missing_ok=True)
    if link == "symlink":
        target.symlink_to(outside)
    else:
        target.hardlink_to(outside)
    before = _tree(project)
    with pytest.raises(InitError):
        initializer.apply(plan)
    assert _tree(project) == before


def test_existing_same_name_directory_is_refused(project: Path) -> None:
    (project / "src/my_package/connector.py").mkdir()
    with pytest.raises(InitError, match="already contains"):
        create_initializer().plan(replace(REQUEST, project_directory=str(project)))


@pytest.mark.parametrize("path", ["pyproject.toml", "umbod-sources.json", "src/my_package/connector.py"])
def test_change_after_plan_is_refused(project: Path, path: str) -> None:
    initializer = create_initializer()
    request = replace(REQUEST, project_directory=str(project))
    initializer.apply(initializer.plan(request))
    plan = initializer.plan(InitRequest(str(project), "another", "another"))
    with (project / path).open("ab") as stream:
        stream.write(b"\n")
    before = _tree(project)
    with pytest.raises(InitError, match="changed"):
        initializer.apply(plan)
    assert _tree(project) == before
