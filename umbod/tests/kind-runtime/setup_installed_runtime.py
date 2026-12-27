import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


FIXTURES = Path(__file__).parent


def greeter_sources(version: str) -> dict[str, dict[str, str]]:
    project = Path(__file__).parent / "greeter"
    greeter = {
        "connector.py": (project / "connector.py.in").read_text(encoding="utf-8"),
        "local_greeting.py": f'def greet() -> str:\n    return "Stored {version}"\n',
    }
    directory = Path(__file__).parent / "mixed"
    mixed = {
        name.removesuffix(".in"): (directory / name).read_text(encoding="utf-8")
        for name in ("connector.py.in", "local_greeting.py.in", "message.txt")
    }
    mixed["local_greeting.py"] = mixed["local_greeting.py"].replace('" A "', f'" {version} "')
    color = "#112233" if version == "A" else "#445566"
    mixed["icon.svg"] = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
        f'<circle cx="8" cy="8" r="6" fill="{color}"/></svg>'
    )

    return {"greeter": greeter, "mixed": mixed}


def materialize(wheel: Path, destination: Path) -> None:
    destination.mkdir(parents=True)
    with ZipFile(wheel) as archive:
        for member in archive.infolist():
            path = Path(member.filename)
            mode = stat.S_IFMT(member.external_attr >> 16)
            if path.is_absolute() or ".." in path.parts or mode not in (0, stat.S_IFREG):
                raise ValueError("Expected relative regular files in fixture wheel")
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                output.write(archive.read(member))


def build_package(project: str, sources: dict[str, dict[str, str]], destination: Path) -> None:
    descriptor = {"version": 1, "connectors": [
        {"directory": name, "files": list(files)} for name, files in sources.items()
    ]}
    with TemporaryDirectory() as root:
        build = Path(root)
        shutil.copyfile(FIXTURES / project / "pyproject.toml", build / "pyproject.toml")
        (build / "umbod-sources.json").write_text(json.dumps(descriptor), encoding="utf-8")
        for name, files in sources.items():
            package = build / "src" / name
            package.mkdir(parents=True)
            for filename, contents in files.items():
                (package / filename).write_text(contents, encoding="utf-8")
            (package / "__init__.py").write_text(
                'raise RuntimeError("Installed package was imported")\n', encoding="utf-8",
            )
        subprocess.run(["uv", "build", "--wheel", "--no-sources"], cwd=build, check=True, timeout=120)
        wheel, = (build / "dist").glob("*.whl")
        materialize(wheel, destination)


def build_images_data(directory: Path) -> None:
    echo = (FIXTURES / "connector/connector.py.in").read_text(encoding="utf-8")
    other = {"connector.py": echo.replace('id="test"', 'id="unselected"').replace("def echo(", "def other_echo(")}
    build_package("connector", {"echo": {"connector.py": echo}, "other": other}, directory / "A/kind-echo")
    shutil.copytree(directory / "A/kind-echo", directory / "B/kind-echo")
    for version in ("A", "B"):
        sources = {**greeter_sources(version), "other": other}
        build_package("greeter", sources, directory / version / "kind-greeter")


if __name__ == "__main__":
    build_images_data(Path(sys.argv[1]))
