import base64
import csv
import hashlib
import json
import subprocess
import sys
from importlib.metadata import distribution
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import umbod_sdk


def invoke(project: Path, arguments: list[str], expected_code: int) -> str:
    result = subprocess.run(
        [str(Path(sys.executable).with_name("umbod-sdk")), "connectors", *arguments, "--project", str(project)],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == expected_code, result.stdout + result.stderr
    return result.stdout + result.stderr


def verify_wheel(project: Path, expected: dict[str, bytes]) -> None:
    subprocess.run(["uv", "build", "--wheel"], cwd=project, check=True)
    wheel, = (project / "dist").glob("*.whl")
    info = "wheel_smoke_connector-0.1.0.dist-info"
    with ZipFile(wheel) as archive:
        assert not any(path.endswith("entry_points.txt") for path in archive.namelist())
        assert f"{info}/umbod-sources.json" not in archive.namelist()
        records = csv.reader(StringIO(archive.read(f"{info}/RECORD").decode()))
        recorded = {path: (digest, size) for path, digest, size in records}
        for path, content in expected.items():
            assert archive.namelist().count(path) == 1
            assert archive.read(path) == content
            digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
            assert recorded[path] == (f"sha256={digest}", str(len(content)))


def verify_project(project: Path) -> None:
    unrelated = project / "src/integration_test"
    unrelated.mkdir(parents=True)
    (unrelated / "__init__.py").write_text('raise RuntimeError("never import")')
    metadata = project / "pyproject.toml"
    metadata.write_text(
        '[project]\nname = "wheel-smoke-connector"\nversion = "0.1.0"\n'
        'requires-python = ">=3.14"\ndependencies = ["umbod-sdk>=0.1.0"]\n'
        '[build-system]\nrequires = ["hatchling>=1.27.0,<2"]\nbuild-backend = "hatchling.build"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/integration_test"]\n'
    )
    (project / "uv.lock").write_text("unchanged lock sentinel")
    descriptor = project / "umbod-sources.json"
    expected = {"integration_test/__init__.py": (unrelated / "__init__.py").read_bytes()}
    for directory in ("first", "second"):
        arguments = ["init", "--name", directory, "--directory", directory]
        before = metadata.read_bytes()
        assert "Preview only" in invoke(project, arguments, 0)
        assert metadata.read_bytes() == before
        package = project / "src" / directory
        assert not package.exists()
        assert "Applied" in invoke(project, [*arguments, "--apply"], 0)
        expected[f"{directory}/connector.py"] = (package / "connector.py").read_bytes()
        invoke(project, ["check"], 0)
    data = json.loads(descriptor.read_bytes())
    for name, content in {
        "helper.py": b'raise RuntimeError("never import")\n',
        "greeting.txt": "Héllo!\r\n".encode(),
        "icon.svg": b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2 2"><circle cx="1" cy="1" r="1"/></svg>',
    }.items():
        (project / "src" / "first" / name).write_bytes(content)
        expected[f"first/{name}"] = content
        data["connectors"][0]["files"].append(name)
    descriptor.write_text(json.dumps(data))
    expected["wheel_smoke_connector-0.1.0.dist-info/extra_metadata/umbod-sources.json"] = descriptor.read_bytes()
    assert "image not verified" in invoke(project, ["check", "--sdk-version", "0.1.0"], 0)
    assert "does not accept" in invoke(project, ["check", "--sdk-version", "0.0.9"], 1)
    assert (project / "uv.lock").read_text() == "unchanged lock sentinel"
    verify_wheel(project, expected)


def main() -> None:
    assert distribution("umbod-sdk").metadata["Name"] == "umbod-sdk"
    assert not Path(sys.executable).with_name("umbod").exists()
    assert Path(umbod_sdk.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    with TemporaryDirectory() as directory:
        verify_project(Path(directory).resolve())


if __name__ == "__main__":
    main()
