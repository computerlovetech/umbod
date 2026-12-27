from os import environ
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


_ASSETS = "umbod/hosting/frontend_assets"
_STANDALONE = ("connector-setup/index.html", "connector-deletion-review/index.html", "connector-upload/index.html")


def _standalone_assets(directory: Path) -> dict[str, str]:
    assets = {}
    for entry in _STANDALONE:
        path = directory / entry
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Frontend build must contain a nonempty {entry}: {directory}")
        assets[str(path)] = f"{_ASSETS}/{entry}"
    return assets


class FrontendBuildHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if version != "standard":
            return
        build_directory = environ.get("UMBOD_FRONTEND_BUILD_DIR")
        standalone = environ.get("UMBOD_STANDALONE_BUILD_DIR")
        if standalone is not None:
            if build_directory is not None:
                raise ValueError("Set only one of UMBOD_FRONTEND_BUILD_DIR and UMBOD_STANDALONE_BUILD_DIR")
            build_data["force_include"].update(_standalone_assets((Path(self.root) / standalone).resolve()))
            return
        if build_directory is None:
            return

        assets_directory = (Path(self.root) / build_directory).resolve()
        if not (assets_directory / "200.html").is_file() or not (assets_directory / "_app").is_dir():
            raise ValueError(
                "UMBOD_FRONTEND_BUILD_DIR must point to a Svelte build directory containing "
                f"200.html and _app/: {assets_directory}"
            )
        _standalone_assets(assets_directory)
        build_data["force_include"][str(assets_directory)] = _ASSETS
