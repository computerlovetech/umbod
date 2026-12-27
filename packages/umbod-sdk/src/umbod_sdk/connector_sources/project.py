import re
import tomllib
from collections.abc import Sequence

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from umbod_sdk.connector_sources.compatibility import validate_dependencies
from umbod_sdk.connector_sources.descriptor import DESCRIPTOR, METADATA_LIMIT, SourceDeclaration

_WHEEL = "tool.hatch.build.targets.wheel"
_MAPPING = {DESCRIPTOR: DESCRIPTOR}


def _table(document: dict[str, object], path: str) -> dict[str, object]:
    table = document
    for part in path.split("."):
        value = table.get(part, {})
        if not isinstance(value, dict):
            raise ValueError(f"[{path}] must be a table")
        table = value
    return table


def _project(document: dict[str, object]) -> list[str]:
    project = _table(document, "project")
    if not project:
        raise ValueError("Missing [project] table")
    if project.get("dynamic", []) != []:
        raise ValueError("Unsupported dynamic project metadata")
    if project.keys() & {"entry-points", "scripts", "gui-scripts", "optional-dependencies"}:
        raise ValueError("Entry points, scripts and optional runtime dependencies are unsupported")
    name, version = project.get("name"), project.get("version")
    if not isinstance(name, str) or not isinstance(version, str):
        raise ValueError("Declare a static project name and version")
    canonicalize_name(name, validate=True)
    Version(version)
    requirements = project.get("dependencies")
    if not isinstance(requirements, list) or not all(isinstance(item, str) for item in requirements):
        raise ValueError("Declare [project].dependencies as a static list of strings")
    return requirements


def _hatchling(document: dict[str, object]) -> dict[str, object]:
    build = _table(document, "build-system")
    if build.get("build-backend") != "hatchling.build" or "backend-path" in build:
        raise ValueError("Use the hatchling.build backend without a backend-path")
    requires = build.get("requires")
    if not isinstance(requires, list) or len(requires) != 1 or not isinstance(requires[0], str):
        raise ValueError("Declare Hatchling in [build-system].requires")
    requirement = Requirement(requires[0])
    if canonicalize_name(requirement.name) != "hatchling" or requirement.url or requirement.marker or requirement.extras:
        raise ValueError("Use an unconditional Hatchling build requirement")
    supported = {
        "tool.hatch.build": {"targets", "ignore-vcs", "dev-mode-dirs"},
        "tool.hatch.build.targets": {"wheel", "sdist"},
        _WHEEL: {"packages", "extra-metadata", "ignore-vcs"},
    }
    for path in ("tool", "tool.hatch", "tool.hatch.metadata", *supported):
        table = _table(document, path)
        if "hooks" in table or path in supported and table.keys() - supported[path]:
            raise ValueError(f"Unsupported build hooks or wheel selection options in [{path}]")
    return _table(document, _WHEEL)


def _parse(raw: bytes) -> dict[str, object]:
    if len(raw) > METADATA_LIMIT:
        raise ValueError("Oversized pyproject.toml")
    try:
        return tomllib.loads(raw.decode())
    except (ValueError, RecursionError):
        raise ValueError("Invalid UTF-8 or malformed TOML in pyproject.toml") from None


def _packages(wheel: dict[str, object]) -> list[str]:
    packages = wheel.get("packages", [])
    if not isinstance(packages, list) or not all(isinstance(path, str) for path in packages):
        raise ValueError("Wheel packages must be a list of strings")
    return packages


def validate_project_metadata(raw: bytes, declarations: Sequence[SourceDeclaration], sdk_version: str) -> None:
    document = _parse(raw)
    validate_dependencies(_project(document), sdk_version)
    wheel = _hatchling(document)
    packages = _packages(wheel)
    if any(not re.fullmatch(r"src/[A-Za-z_][A-Za-z0-9_]*", path) for path in packages):
        raise ValueError("Use explicit flat src package paths in Hatch wheel packages")
    if len({path.lower() for path in packages}) != len(packages):
        raise ValueError("Duplicate or aliased Hatch wheel packages")
    if any(f"src/{item.directory}" not in packages for item in declarations):
        raise ValueError("Include each connector src directory in Hatch wheel packages")
    if wheel.get("extra-metadata") != _MAPPING:
        raise ValueError("Map umbod-sources.json to itself in Hatch wheel extra-metadata")


def add_package(raw: bytes, directory: str) -> bytes:
    document = _parse(raw)
    wheel = _hatchling(document)
    path = f"src/{directory}"
    packages = _packages(wheel)
    if "packages" not in wheel:
        raw += f'\n[{_WHEEL}]\npackages = ["{path}"]\nignore-vcs = true\n'.encode()
    elif path not in packages:
        starts = list(re.finditer(rb"(?m)^[ \t]*packages[ \t]*=[ \t]*\[", raw))
        if len(starts) != 1:
            raise ValueError("Add the directory explicitly to Hatch wheel packages")
        start = starts[0].end()
        raw = raw[:start] + f'"{path}", '.encode() + raw[start:]
        wheel["packages"] = [path, *packages]
        if _parse(raw) != document:
            raise ValueError("Cannot safely extend the Hatch wheel packages list")
    if "extra-metadata" not in wheel:
        raw += f'\n[{_WHEEL}.extra-metadata]\n"{DESCRIPTOR}" = "{DESCRIPTOR}"\n'.encode()
    return raw
