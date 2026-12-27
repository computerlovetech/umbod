import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path


def render(chart: Path, values: dict[str, object], *flags: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["helm", "template", "umbod", str(chart), "-f", "-", *flags],
        input=json.dumps(values),
        capture_output=True,
        text=True,
        check=False,
    )


def reject(chart: Path, values: dict[str, object]) -> None:
    result = render(chart, values)
    if not result.returncode:
        raise SystemExit(f"Accepted invalid connector delivery: {str(values)[:300]}")


def validate_rejections(chart: Path, package: dict[str, object]) -> None:
    selection = {"generation": 1, "packages": [package]}
    reject(chart, {"plugins": {}})
    reject(chart, {"installedConnectors": None})
    for worker in ("api", "mcp"):
        for key in ("UMBOD_INSTALLED_CONNECTORS", "umbod_installed_connectors", "PYTHONPATH"):
            reject(chart, {"core": {worker: {"env": {key: "override"}}}})
        reject(chart, {"core": {worker: {"image": {"repository": "other"}}}})
    for invalid in ({}, {"generation": 1}, {"packages": []}, {**selection, "other": 1}):
        reject(chart, {"installedConnectors": invalid})
    for generation in (0, -1, 1.5, 2**63, "1", True):
        reject(chart, {"installedConnectors": {**selection, "generation": generation}})
    for invalid in (
        {"extra": True},
        {"name": "Bad_Name"},
        {"name": "a--b"},
        {"name": ""},
        {"directories": []},
        {"directories": ["CON"]},
        {"directories": ["a/b"]},
        {"directories": ["a" * 65]},
        {"directories": ["echo", "Echo"]},
        {"directories": [f"dir{i}" for i in range(17)]},
    ):
        reject(chart, {"installedConnectors": {"generation": 1, "packages": [{**package, **invalid}]}})
    for path in ("relative", "/", "/.", "//host", "/a/../b", "/a/*", "/a/\n", "/" + "a" * 65536):
        reject(chart, {"installedConnectors": {"generation": 1, "packages": [{**package, "dist_info": path}]}})
    for packages in (
        [package, {**package, "dist_info": "/opt/other.dist-info"}],
        [package, {**package, "name": "other", "dist_info": "/OPT/./sample-1.dist-info"}],
        [{**package, "name": f"p{i}", "dist_info": f"/opt/p{i}.dist-info"} for i in range(17)],
    ):
        reject(chart, {"installedConnectors": {"generation": 1, "packages": packages}})


def validate_workers(chart: Path, packages: list[dict[str, object]], generation: int, *flags: str) -> None:
    image = {"repository": "registry.example.test/derived", "tag": "immutable"}
    values = {"core": {"image": image}, "installedConnectors": {"generation": 1, "packages": packages}}
    result = render(chart, values, "--set", f"installedConnectors.generation={generation}", *flags)
    if result.returncode:
        raise SystemExit(result.stderr)
    name = "UMBOD_INSTALLED_CONNECTORS"
    if result.stdout.count(name) != 2:
        raise SystemExit("Selection must reach exactly two workers and no migrations")
    for worker in ("api", "mcp"):
        container = result.stdout.split(f"\n        - name: {worker}\n", 1)[1].split("\n        - name:", 1)[0]
        if 'image: "registry.example.test/derived:immutable"' not in container:
            raise SystemExit(f"Missing shared derived image on {worker}")
        value = re.search(rf"name: {name}\n\s+value: (.+)", container)
        expected = {"generation": generation, "packages": packages}
        serialized = json.dumps(expected, separators=(",", ":"), sort_keys=True)
        if not value or json.loads(value[1]) != serialized.replace("$", "$$"):
            raise SystemExit(f"Incorrect selection on {worker}")


def main(chart: Path) -> None:
    with tarfile.open(chart) as archive:
        for name in archive.getnames():
            if not re.fullmatch(r"umbod/(\.helmignore|Chart\.yaml|README\.md|values\.yaml|values\.schema\.json|templates/.+)", name):
                raise SystemExit(f"Unexpected chart member: {name}")
    plain = render(chart, {})
    if plain.returncode or "UMBOD_INSTALLED_CONNECTORS" in plain.stdout:
        raise SystemExit(plain.stderr or "Unselected chart must omit connector delivery")
    package = {"name": "sample", "dist_info": "/opt/sample-1.dist-info", "directories": ["echo", "other"]}
    second = {"name": "sample-2", "dist_info": "/opt/$(HOST)/sample-2.dist-info", "directories": ["echo"]}
    validate_workers(chart, [package, second], 1)
    validate_workers(chart, [], 2**63 - 1, "--is-upgrade", "--set", "persistence.enabled=true")
    validate_rejections(chart, package)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
