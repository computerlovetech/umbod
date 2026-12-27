import csv
from base64 import urlsafe_b64encode
from contextlib import ExitStack
from dataclasses import dataclass, field
from email.parser import Parser
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from io import StringIO
from pathlib import Path
from typing import Protocol

from packaging.metadata import InvalidMetadata, Metadata
from packaging.utils import canonicalize_name
from packaging.version import Version
from umbod_sdk.connector_sources.compatibility import validate_dependencies
from umbod_sdk.connector_sources.descriptor import DESCRIPTOR, METADATA_LIMIT, SourceDeclaration, parse_descriptor
from umbod_sdk.connector_sources.project import validate_project_metadata

from umbod.core.connectors.sdk.installed.models import InstalledPackage
from umbod.core.connectors.sdk.source import MAX_DRAFT_SOURCE_BYTES, ConnectorSource, InvalidConnectorSource, make_source

from .source_files import AnchoredFiles


_RECORD_BYTES = 1024 * 1024


class DistributionFiles(Protocol):
    def read(self, directory: str, filename: str, limit: int) -> bytes: ...


@dataclass(frozen=True, slots=True)
class InstalledSource:
    directory: str
    source: ConnectorSource = field(repr=False)


def _check_identity(directory: str, raw: bytes) -> None:
    metadata = Parser().parsestr(raw.decode(), headersonly=True)
    if metadata.defects or b"\x00" in raw or "Dynamic" in metadata or not directory.endswith(".dist-info"):
        raise InvalidConnectorSource
    metadata_version, = metadata.get_all("Metadata-Version", [])
    name, = metadata.get_all("Name", [])
    validate_dependencies(metadata.get_all("Requires-Dist", []), version("umbod-sdk"))
    release, = metadata.get_all("Version", [])
    stem, number = directory.removesuffix(".dist-info").rsplit("-", 1)
    try:
        identity = Metadata.from_raw({"metadata_version": metadata_version, "name": name, "version": release})
    except* InvalidMetadata:
        raise InvalidConnectorSource from None
    if canonicalize_name(identity.name) != canonicalize_name(stem, validate=True) or Version(number) != identity.version:
        raise InvalidConnectorSource


class _RecordedFiles:
    def __init__(self, directory: str, files: DistributionFiles) -> None:
        self._files = files
        self._records: dict[str, tuple[str, str]] = {}
        raw = files.read(directory, "RECORD", _RECORD_BYTES)
        descriptor = f"{directory}/extra_metadata/{DESCRIPTOR}"
        seen: set[str] = set()
        for row in csv.reader(StringIO(raw.decode(), newline=""), strict=True):
            path, digest, size = row
            key = path.casefold()
            if key in seen or "\\" in path or not path.isprintable() or any(p in ("", ".", "..") for p in path.split("/")):
                raise InvalidConnectorSource
            if key.split("/")[-1] == DESCRIPTOR and path != descriptor:
                raise InvalidConnectorSource
            seen.add(key)
            self._records[path] = digest, size

    def read(self, directory: str, filename: str, limit: int) -> bytes:
        path = f"{directory}/{filename}"
        if path not in self._records:
            raise InvalidConnectorSource
        raw = self._files.read(directory, filename, limit)
        digest = urlsafe_b64encode(sha256(raw).digest()).rstrip(b"=").decode("ascii")
        if self._records[path] != (f"sha256={digest}", str(len(raw))):
            raise InvalidConnectorSource
        return raw


def _read_connector(files: DistributionFiles, prefix: str, declaration: SourceDeclaration) -> InstalledSource:
    remaining = MAX_DRAFT_SOURCE_BYTES
    contents: dict[str, str] = {}
    for name in declaration.files:
        raw = files.read(prefix + declaration.directory, name, remaining)
        remaining -= len(raw)
        contents[name] = raw.decode()
    return InstalledSource(declaration.directory, make_source(contents.pop("connector.py"), contents))


def installed_sources(directory: str, files: DistributionFiles) -> tuple[InstalledSource, ...]:
    try:
        recorded = _RecordedFiles(directory, files)
        _check_identity(directory, recorded.read(directory, "METADATA", METADATA_LIMIT))
        declarations = parse_descriptor(recorded.read(f"{directory}/extra_metadata", DESCRIPTOR, METADATA_LIMIT))
        return tuple(_read_connector(recorded, "", item) for item in declarations)
    except (ValueError, RecursionError, csv.Error, OSError, PackageNotFoundError):
        failure = InvalidConnectorSource()
    raise failure


def read_installed_sources(dist_info: Path) -> tuple[InstalledSource, ...]:
    try:
        if not dist_info.name.endswith(".dist-info"):
            raise InvalidConnectorSource
        with ExitStack() as resources:
            files = AnchoredFiles(dist_info.absolute().parent, resources)
            files.require_absent(dist_info.name, DESCRIPTOR)
            sources = installed_sources(dist_info.name, files)
            files.verify_directories()
            return sources
    except (OSError, ValueError, NotImplementedError):
        failure = InvalidConnectorSource()
    raise failure


def read_project_sources(project: Path) -> tuple[InstalledSource, ...]:
    try:
        with ExitStack() as resources:
            files = AnchoredFiles(project.absolute(), resources)
            files.require_absent("", "hatch.toml")
            declarations = parse_descriptor(files.read("", DESCRIPTOR, METADATA_LIMIT))
            validate_project_metadata(files.read("", "pyproject.toml", METADATA_LIMIT), declarations, version("umbod-sdk"))
            for item in declarations:
                files.require_contents(f"src/{item.directory}", item.files)
            sources = tuple(_read_connector(files, "src/", item) for item in declarations)
            files.verify_directories()
            return sources
    except (OSError, ValueError, NotImplementedError, RecursionError, PackageNotFoundError):
        failure = InvalidConnectorSource()
    raise failure


class InstalledDistributionReader:
    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        path = Path(package.dist_info)
        sources = read_installed_sources(path)
        verified_name, _ = path.name.removesuffix(".dist-info").rsplit("-", 1)
        if canonicalize_name(verified_name) != package.name:
            raise InvalidConnectorSource
        return {item.directory: item.source for item in sources if item.directory in package.directories}
