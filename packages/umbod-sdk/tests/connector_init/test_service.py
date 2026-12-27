import json
import tomllib
from dataclasses import replace

import pytest

from umbod_sdk.connector_checks.models import ProjectContents
from umbod_sdk.connector_init import ConnectorInitializer, InitError, InitPlan, InitRequest
from umbod_sdk.connector_init.models import ProjectSnapshot

METADATA = b'''# preserve this comment
[project]
name = "sample"
version = "1.0"
dependencies = ["umbod-sdk>=0.1.0"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/my_package"]
'''
REQUEST = InitRequest(".", "my-connector", "my_package")


class MemoryProject:
    def __init__(self, metadata: bytes) -> None:
        self.metadata = metadata
        self.files: dict[str, bytes] = {}

    def inspect(self, request: InitRequest) -> ProjectSnapshot:
        if request.directory in self.files:
            raise InitError("Directory already exists")
        return ProjectSnapshot(ProjectContents(self.metadata, b"", ()), ())

    def commit(self, plan: InitPlan) -> None:
        self.metadata = plan.metadata
        self.files[plan.request.directory] = plan.source.encode()
        self.files["umbod-sources.json"] = plan.descriptor


def test_preview_preserves_project_and_exposes_complete_changes() -> None:
    files = MemoryProject(METADATA)
    plan = ConnectorInitializer(files).plan(REQUEST)
    assert files.metadata == METADATA
    assert files.files == {}
    assert 'id="my-connector"' in plan.source
    assert "plugin_api" not in plan.source
    assert "plugin =" not in plan.source
    assert json.loads(plan.descriptor) == {
        "version": 1, "connectors": [{"directory": "my_package", "files": ["connector.py"]}]
    }


def test_apply_preserves_existing_metadata_bytes_and_creates_source() -> None:
    files = MemoryProject(METADATA)
    initializer = ConnectorInitializer(files)
    plan = initializer.plan(REQUEST)
    initializer.apply(plan)
    assert files.metadata.startswith(METADATA)
    assert files.files[REQUEST.directory] == plan.source.encode()
    assert files.files["umbod-sources.json"] == plan.descriptor
    document = tomllib.loads(files.metadata.decode())
    assert "entry-points" not in document["project"]
    assert document["tool"]["hatch"]["build"]["targets"]["wheel"]["extra-metadata"] == {
        "umbod-sources.json": "umbod-sources.json"
    }


@pytest.mark.parametrize("name", ["My-connector", "my_connector", "my--connector", "", "1-my", "a" * 65])
def test_invalid_names_refused(name: str) -> None:
    with pytest.raises(InitError, match="--name"):
        ConnectorInitializer(MemoryProject(METADATA)).plan(replace(REQUEST, name=name))


@pytest.mark.parametrize("directory", ["a.b", "../a", "/absolute", "1hello", "nul", "mypäckage", "a" * 65])
def test_invalid_directory_refused(directory: str) -> None:
    with pytest.raises(InitError, match="directory"):
        ConnectorInitializer(MemoryProject(METADATA)).plan(replace(REQUEST, directory=directory))


@pytest.mark.parametrize("metadata", [
    b"not toml = [",
    b"\xff",
    b"[build-system]\nbuild-backend = 'hatchling.build'",
    METADATA.replace(b'hatchling.build', b'setuptools.build_meta'),
    METADATA.replace(b'[project]\n', b'[project]\ndynamic = ["entry-points"]\n'),
    METADATA.replace(b'[project]\n', b'[project]\ndynamic = [1]\n'),
    METADATA.replace(b'packages = ["src/my_package"]', b'packages = ["src/my_package", 1]'),
    METADATA.replace(b'[project]\n', b'[project]\nentry-points = { other = "value" }\n'),
    METADATA + b'\n[project.entry-points."umbod.connectors"]\n',
    METADATA + b'\n[project.entry-points."umbod.connectors"]\nold = "x:y"\n',
    METADATA + b'\n[tool.hatch.build.hooks.custom]\n',
    METADATA + b'\nexclude = ["*.txt"]\n',
])
def test_unsupported_metadata_refused(metadata: bytes) -> None:
    with pytest.raises(InitError):
        ConnectorInitializer(MemoryProject(metadata)).plan(REQUEST)


@pytest.mark.parametrize("path,replacement", [
    ("tool", b'tool = "scalar"\n'),
    ("tool.hatch", b'[tool]\nhatch = "scalar"\n'),
    ("tool.hatch.build", b'[tool.hatch]\nbuild = "scalar"\n'),
    ("tool.hatch.build.targets", b'[tool.hatch.build]\ntargets = "scalar"\n'),
    ("tool.hatch.build.targets.wheel", b'[tool.hatch.build.targets]\nwheel = "scalar"\n'),
])
def test_scalar_hatch_intermediate_reports_exact_path(path: str, replacement: bytes) -> None:
    base = METADATA.split(b"[tool.hatch.build.targets.wheel]")[0]
    metadata = replacement + base if path == "tool" else base + replacement
    with pytest.raises(InitError) as caught:
        ConnectorInitializer(MemoryProject(metadata)).plan(REQUEST)
    assert f"[{path}] must be a table" in str(caught.value)


def test_changed_metadata_since_plan_is_not_overwritten() -> None:
    files = MemoryProject(METADATA)
    initializer = ConnectorInitializer(files)
    plan = initializer.plan(REQUEST)
    files.metadata += b"\n# concurrent edit\n"
    with pytest.raises(InitError, match="changed"):
        initializer.apply(plan)
    assert files.files == {}
    assert files.metadata.endswith(b"# concurrent edit\n")


@pytest.mark.parametrize("replacement", [b"replacement", b"generated"])
def test_failed_commit_never_cleans_up_concurrent_work(replacement: bytes) -> None:
    class ReplacedFiles(MemoryProject):
        def commit(self, plan: InitPlan) -> None:
            self.files[plan.request.directory] = replacement
            raise PermissionError("write denied")

    files = ReplacedFiles(METADATA)
    initializer = ConnectorInitializer(files)
    with pytest.raises(InitError, match="No automatic cleanup"):
        initializer.apply(initializer.plan(REQUEST))
    assert files.files[REQUEST.directory] == replacement
    assert files.metadata == METADATA


def test_collision_since_plan_is_not_overwritten() -> None:
    files = MemoryProject(METADATA)
    initializer = ConnectorInitializer(files)
    plan = initializer.plan(REQUEST)
    files.files[REQUEST.directory] = b"existing"
    with pytest.raises(InitError, match="already exists"):
        initializer.apply(plan)
    assert files.files[REQUEST.directory] == b"existing"
