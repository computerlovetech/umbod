import json
from pathlib import Path

import pytest

from umbod_sdk.connector_checks.checker import ConnectorProjectChecker
from umbod_sdk.connector_checks.models import ProjectContents, ProjectSource
from umbod_sdk.connector_sources.descriptor import parse_descriptor
from umbod_sdk.connector_sources.project import validate_project_metadata

METADATA = b'''[project]
name = "sample"
version = "1.0"
dependencies = ["umbod-sdk>=0.1.0"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/my_package"]
extra-metadata = {"umbod-sources.json" = "umbod-sources.json"}
'''
DESCRIPTOR = b'{"version":1,"connectors":[{"directory":"my_package","files":["connector.py"]}]}'


class MemoryReader:
    def __init__(self, source: str) -> None:
        self.source = source

    def read(self, project: Path) -> ProjectContents:
        declared, = parse_descriptor(DESCRIPTOR)
        return ProjectContents(METADATA, DESCRIPTOR, (ProjectSource(declared, {"connector.py": self.source}),))


def test_project_checker_never_evaluates_sources() -> None:
    checker = ConnectorProjectChecker(MemoryReader("raise RuntimeError('never import')"))
    assert checker.check(Path("."), "0.1.0") == ("my_package",)


@pytest.mark.parametrize("source", ["", " ", "x" * 65537, "\0"])
def test_project_checker_rejects_invalid_logical_sources(source: str) -> None:
    checker = ConnectorProjectChecker(MemoryReader(source))
    with pytest.raises(ValueError, match="source|entry"):
        checker.check(Path("."), "0.1.0")


@pytest.mark.parametrize("raw", [
    b"{}",
    b"\xff",
    b"[" * 1024,
    DESCRIPTOR + b" " * 65536,
    DESCRIPTOR.replace(b'"version":1', b'"version":true'),
    DESCRIPTOR.replace(b'"version":1', b'"version":2'),
    DESCRIPTOR.replace(b'"version":1', b'"version":1,"version":1'),
    DESCRIPTOR.replace(b'"directory"', b'"plugin":"module:export","directory"'),
    DESCRIPTOR.replace(b'"directory"', b'"directory":"other","directory"'),
    DESCRIPTOR.replace(b'"my_package"', b'"../other"'),
    DESCRIPTOR.replace(b'"my_package"', b'"CON"'),
    DESCRIPTOR.replace(b'"connector.py"', b'"Connector.py"'),
    DESCRIPTOR.replace(b'"connector.py"', b'"connector.py","connector.py"'),
    DESCRIPTOR.replace(b'"connector.py"', b'"connector.py","../thing.txt"'),
    DESCRIPTOR.replace(b'"connector.py"', b'"connector.py","other.svg"'),
])
def test_invalid_descriptor_is_refused(raw: bytes) -> None:
    with pytest.raises(ValueError, match="."):
        parse_descriptor(raw)


@pytest.mark.parametrize("names", [[], ["item", "ITEM"], [f"item{i}" for i in range(17)]])
def test_ambiguous_or_out_of_range_directory_lists_are_refused(names: list[str]) -> None:
    connectors = [{"directory": name, "files": ["connector.py"]} for name in names]
    raw = json.dumps({"version": 1, "connectors": connectors}).encode()
    with pytest.raises(ValueError, match="directory|directories"):
        parse_descriptor(raw)


def test_descriptor_allows_sixteen_independent_directories() -> None:
    connectors = [{"directory": f"item{i}", "files": ["connector.py", "icon.svg"]} for i in range(16)]
    declarations = parse_descriptor(json.dumps({"version": 1, "connectors": connectors}).encode())
    assert [item.model_dump() for item in declarations] == connectors


@pytest.mark.parametrize("raw", [
    METADATA.replace(b'packages', b'only-include'),
    METADATA.replace(b'["src/my_package"]', b'["src/my_package", "src/My_Package"]'),
    METADATA.replace(b'["src/my_package"]', b'["src/my_package", "src/../other"]'),
    METADATA.replace(b'src/my_package', b'src/another'),
    METADATA.replace(b'["src/my_package"]', b'["src/my_package", "src/my_package"]'),
    METADATA.replace(b'= "umbod-sources.json"', b'= "extra_metadata/umbod-sources.json"'),
    METADATA.split(b'extra-metadata')[0],
    METADATA + b'exclude = ["*.txt"]',
    METADATA + b'[tool.hatch.build.hooks.custom]',
    METADATA + b'[tool.hatch.metadata.hooks.custom]',
    METADATA + b'[project.optional-dependencies]\nfoo = ["httpx"]',
    METADATA + b'[project.scripts]\nfoo = "my_package:foo"',
    METADATA + b'[project.entry-points."umbod.connectors"]\nfoo = "my_package:foo"',
    METADATA.replace(b'hatchling.build', b'setuptools.build_meta'),
    METADATA.replace(b'[build-system]', b'[build-system]\nbackend-path = ["."]'),
])
def test_unsupported_project_layout_fails_before_build(raw: bytes) -> None:
    with pytest.raises(ValueError, match="."):
        validate_project_metadata(raw, parse_descriptor(DESCRIPTOR), "0.1.0")
