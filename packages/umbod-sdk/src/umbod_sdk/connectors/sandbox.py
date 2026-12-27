from importlib.resources import files
from pathlib import Path

from umbod_sdk.connectors._mount import PORTABLE_SDK_MOUNT_FILES


def materialize_portable_sdk(root: Path) -> None:
    sources = files("umbod_sdk.connectors")
    package = root / "umbod_sdk"
    connectors = package / "connectors"
    connectors.mkdir(parents=True)
    (package / "__init__.py").touch()
    for mounted_name, source_name in PORTABLE_SDK_MOUNT_FILES.items():
        (connectors / mounted_name).write_bytes(sources.joinpath(source_name).read_bytes())
