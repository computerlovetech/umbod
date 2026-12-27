import json
from pathlib import PurePosixPath

from packaging.utils import canonicalize_name
from pydantic import ConfigDict, Field

from umbod_sdk.connector_sources.descriptor import ConnectorDirectory

from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection
from umbod.core.connectors.sdk.installed.ports import InstalledReader
from umbod.proxies import Model

from .installed_sources import InstalledDistributionReader


class InvalidInstalledSelection(ValueError):
    pass


class _Package(Model):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str
    dist_info: str
    directories: list[ConnectorDirectory] = Field(min_length=1, max_length=16)

    def selection(self) -> InstalledPackage:
        if canonicalize_name(self.name, validate=True) != self.name:
            raise InvalidInstalledSelection
        path = PurePosixPath(self.dist_info)
        if path.anchor != "/" or ".." in path.parts or not path.name:
            raise InvalidInstalledSelection
        if not self.dist_info.isprintable() or any(char in self.dist_info for char in "*?[]\\"):
            raise InvalidInstalledSelection
        if len({item.casefold() for item in self.directories}) != len(self.directories):
            raise InvalidInstalledSelection
        return InstalledPackage(self.name, str(path), tuple(sorted(self.directories)))


class _Document(Model):
    model_config = ConfigDict(extra="forbid", strict=True)

    generation: int = Field(gt=0, le=2**63 - 1)
    packages: list[_Package] = Field(max_length=16)

    def selection(self) -> InstalledSelection:
        packages = tuple(sorted((item.selection() for item in self.packages), key=lambda item: item.name))
        if len({item.name for item in packages}) != len(packages):
            raise InvalidInstalledSelection
        if len({item.dist_info.casefold() for item in packages}) != len(packages):
            raise InvalidInstalledSelection
        return InstalledSelection(self.generation, packages)


def _unique_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidInstalledSelection
    return result


def parse_installed_selection(document: str) -> InstalledSelection:
    try:
        if len(document.encode()) <= 64 * 1024:
            data = json.loads(document, object_pairs_hook=_unique_json_keys)
            return _Document.model_validate(data).selection()
    except (ValueError, RecursionError):
        pass
    raise InvalidInstalledSelection


def create_installed_connector_input(document: str) -> tuple[InstalledSelection, InstalledReader] | None:
    try:
        selection = parse_installed_selection(document)
    except InvalidInstalledSelection:
        return None
    return selection, InstalledDistributionReader()
