from os import environ
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class FrontendBuildHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        build_directory = environ.get("UMBOD_FRONTEND_BUILD_DIR")
        if version != "standard" or build_directory is None:
            return

        assets_directory = (Path(self.root) / build_directory).resolve()
        if not (assets_directory / "200.html").is_file() or not (assets_directory / "_app").is_dir():
            raise ValueError(
                "UMBOD_FRONTEND_BUILD_DIR must point to a Svelte build directory containing "
                f"200.html and _app/: {assets_directory}"
            )
        build_data["force_include"][str(assets_directory)] = "umbod/hosting/frontend_assets"
