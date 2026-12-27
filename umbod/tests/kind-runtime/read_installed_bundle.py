import json
from pathlib import Path
import sys


def main(directory: str) -> None:
    root = Path("/opt/umbod-connectors/kind-greeter")
    metadata = root / "kind_greeter-1.0.dist-info/extra_metadata/umbod-sources.json"
    descriptor = json.loads(metadata.read_bytes())
    connector, = [entry for entry in descriptor["connectors"] if entry["directory"] == directory]
    files = {name: (root / directory / name).read_bytes().decode("utf-8") for name in connector["files"]}
    json.dump({"source": files.pop("connector.py"), "files": files}, sys.stdout)


if __name__ == "__main__":
    main(sys.argv[1])
