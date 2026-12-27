import json
import os
from pathlib import Path

import pytest

from tests.support.connector_sources import record_bytes, write_record
from umbod.core.connectors.sdk.installed.models import InstalledPackage
from umbod.core.connectors.sdk.installed.ports import InstalledReader
from umbod.core.connectors.sdk.source import InvalidConnectorSource, make_source
from umbod.infrastructure.sdk_connectors.installed_sources import (
    DistributionFiles,
    InstalledDistributionReader,
    InstalledSource,
    installed_sources,
    read_installed_sources,
)


_INFO = "local_greeter-1.0.dist-info"
_DESCRIPTOR = f"{_INFO}/extra_metadata/umbod-sources.json"
_ENTRY = "greeter/connector.py"
_FILES = ["connector.py", "message.txt"]
_DECLARATION = {"directory": "greeter", "files": _FILES}
_METADATA = b"Metadata-Version: 2.1\nName: local-greeter\nVersion: 1.0\nRequires-Dist: umbod-sdk>=0.1.0\n"
_CONTENTS = {
    _DESCRIPTOR: json.dumps({"version": 1, "connectors": [_DECLARATION]}).encode(),
    f"{_INFO}/METADATA": _METADATA,
    _ENTRY: b"entry\r\n",
    "greeter/message.txt": "hej æ\r\n".encode(),
}
_RECORD = record_bytes(_CONTENTS)


class MemoryFiles:
    def __init__(self) -> None:
        self.contents = {**_CONTENTS, f"{_INFO}/RECORD": _RECORD + b"greeter/__init__.py,,\n"}

    def replace(self, path: str, data: bytes) -> None:
        self.contents[path] = data
        if path != f"{_INFO}/RECORD":
            self.contents[f"{_INFO}/RECORD"] = record_bytes({**_CONTENTS, path: data})

    def read(self, directory: str, filename: str, limit: int) -> bytes:
        data = self.contents[f"{directory}/{filename}"]
        if len(data) > limit:
            raise OSError
        return data


@pytest.fixture
def distribution(tmp_path: Path) -> Path:
    root = tmp_path.resolve()
    for name, data in MemoryFiles().contents.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
    return root / _INFO


def test_reader_returns_only_exact_selected_directories(distribution: Path) -> None:
    reader: InstalledReader = InstalledDistributionReader()
    package = InstalledPackage("local-greeter", str(distribution), ("greeter", "missing"))
    assert reader.read(package) == {"greeter": make_source("entry\r\n", {"message.txt": "hej æ\r\n"})}
    assert reader.read(InstalledPackage("local-greeter", str(distribution), ("Greeter",))) == {}


def test_reader_rejects_mismatched_selection_identity(distribution: Path) -> None:
    reader: InstalledReader = InstalledDistributionReader()
    with pytest.raises(InvalidConnectorSource):
        reader.read(InstalledPackage("different", str(distribution), ("greeter",)))


def test_declared_sources_preserve_exact_bytes_and_ignore_unrelated_records(distribution: Path) -> None:
    files: DistributionFiles = MemoryFiles()
    expected = InstalledSource("greeter", make_source("entry\r\n", {"message.txt": "hej æ\r\n"}))
    assert installed_sources(_INFO, files) == read_installed_sources(distribution) == (expected,)


@pytest.mark.parametrize("connectors", [
    [], [_DECLARATION] * 17, [_DECLARATION, _DECLARATION],
    [_DECLARATION, {"directory": "Greeter", "files": _FILES}],
    [{"directory": "../other", "files": _FILES}],
    [{"directory": "greeter", "files": ["message.txt"]}],
    [{"directory": "greeter", "files": [*_FILES, "connector.py"]}],
    [{"directory": "greeter", "files": [*_FILES, "message.txt"]}],
    [{"directory": "greeter", "files": [*_FILES, "Message.txt"]}],
    [{"directory": "greeter", "files": [*_FILES, "../escape.py"]}],
    [{"directory": "greeter", "files": [*_FILES, "sys.py"]}],
    [{**_DECLARATION, "plugin": "untrusted"}],
])
def test_bad_declarations_are_rejected_before_source_reads(connectors: list[object]) -> None:
    files = MemoryFiles()
    files.replace(_DESCRIPTOR, json.dumps({"version": 1, "connectors": connectors}).encode())
    files.contents.pop(_ENTRY)
    with pytest.raises(InvalidConnectorSource):
        installed_sources(_INFO, files)


@pytest.mark.parametrize("path,data", [
    (_DESCRIPTOR, b'{"version":1,"version":1,"connectors":[{"directory":"greeter","files":["connector.py"]}]}'),
    (_DESCRIPTOR, b'{"version":true,"connectors":[{"directory":"greeter","files":["connector.py"]}]}'),
    (_DESCRIPTOR, b'{"version":1,"unknown":1,"connectors":[{"directory":"greeter","files":["connector.py"]}]}'),
    (_DESCRIPTOR, b"[" * 60000),
    (f"{_INFO}/METADATA", _METADATA.replace(b"2.1", b"2.999")),
    (f"{_INFO}/METADATA", _METADATA.replace(b"2.1", b"1.99")),
    (f"{_INFO}/METADATA", _METADATA.replace(b"1.0", b"invalid-version")),
    (f"{_INFO}/METADATA", _METADATA + b"Name: local-greeter\n"),
    (f"{_INFO}/METADATA", _METADATA.replace(b"1.0", b"2.0")),
    (f"{_INFO}/METADATA", _METADATA.replace(b"local-greeter", b"other")),
    (f"{_INFO}/RECORD", _RECORD.split(b"\n", 1)[1]),
    (f"{_INFO}/RECORD", _RECORD.replace(b"greeter/message.txt", b"other.txt")),
    (f"{_INFO}/RECORD", _RECORD + b"greeter/message.txt,,\n"),
    (f"{_INFO}/RECORD", _RECORD + b"GREETER/message.txt,,\n"),
    (f"{_INFO}/RECORD", _RECORD + b"../greeter/message.txt,,\n"),
    (f"{_INFO}/RECORD", _RECORD + b"unrelated,invalid\n"),
    (f"{_INFO}/RECORD", _RECORD.replace(b"sha256=", b"invalid=")),
    (f"{_INFO}/RECORD", _RECORD.replace(b"sha256=", b"sha256=A")),
    (f"{_INFO}/RECORD", _RECORD.replace(b",7\n", b",-1\n")),
    (f"{_INFO}/RECORD", _RECORD.replace(b",7\n", b",8\n")),
    (f"{_INFO}/RECORD", _RECORD.replace(b",7\n", b",\n")),
    (f"{_INFO}/RECORD", _RECORD + f"{_INFO}/umbod-sources.json,,\n".encode()),
    (f"{_INFO}/METADATA", _METADATA + b"Dynamic: Requires-Dist\n"),
    (f"{_INFO}/METADATA", _METADATA + b"Requires-Dist: requests\n"),
    (f"{_INFO}/METADATA", _METADATA + b"Requires-Dist: umbod-sdk>=0.1.0\n"),
    (_ENTRY, b"\xff"),
    ("greeter/message.txt", b"\x00"),
])
def test_malformed_distribution_rejects_complete_snapshot(path: str, data: bytes) -> None:
    files = MemoryFiles()
    files.replace(path, data)
    with pytest.raises(InvalidConnectorSource) as error:
        installed_sources(_INFO, files)
    assert not str(error.value)
    assert error.value.__context__ is None


@pytest.mark.parametrize("requirement", [
    b"", b"umbod-sdk", b"umbod-sdk>=9999", b"umbod-sdk[dev]>=0.1.0",
    b"umbod-sdk @ https://example.invalid", b'umbod-sdk>=0.1.0; python_version >= "3"',
])
def test_installed_dependencies_are_checked_against_host_sdk(requirement: bytes) -> None:
    files = MemoryFiles()
    metadata = _METADATA.partition(b"Requires-Dist:")[0]
    if requirement:
        metadata += b"Requires-Dist: " + requirement + b"\n"
    files.replace(f"{_INFO}/METADATA", metadata)
    with pytest.raises(InvalidConnectorSource):
        installed_sources(_INFO, files)


@pytest.mark.parametrize("name", [_DESCRIPTOR, _ENTRY, "greeter/message.txt", f"{_INFO}/METADATA"])
def test_changed_content_with_same_length_is_rejected(distribution: Path, name: str) -> None:
    path = distribution.parent / name
    data = path.read_bytes()
    path.write_bytes(data.replace(b"greeter", b"greeteR") if b"greeter" in data else data.upper())
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(distribution)


@pytest.mark.parametrize("both", [True, False])
def test_legacy_or_ambiguous_descriptor_is_rejected(distribution: Path, both: bool) -> None:
    descriptor = distribution.parent / _DESCRIPTOR
    legacy = distribution / "umbod-sources.json"
    if both:
        legacy.write_bytes(descriptor.read_bytes())
    else:
        descriptor.rename(legacy)
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(distribution)


@pytest.mark.parametrize("name", [_DESCRIPTOR, f"{_INFO}/RECORD", f"{_INFO}/METADATA", _ENTRY])
@pytest.mark.parametrize("replacement", ["missing", "symlink", "hardlink", "fifo", "directory"])
def test_only_regular_single_link_files_are_accepted(distribution: Path, name: str, replacement: str) -> None:
    path = distribution.parent / name
    original = path.rename(distribution.parent / "original")
    if replacement == "symlink":
        path.symlink_to(original)
    if replacement == "hardlink":
        path.hardlink_to(original)
    if replacement == "fifo":
        os.mkfifo(path)
    if replacement == "directory":
        path.mkdir()
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(distribution)


@pytest.mark.parametrize("name", [_INFO, f"{_INFO}/extra_metadata", "greeter"])
def test_sibling_directory_links_are_rejected(distribution: Path, name: str) -> None:
    directory = distribution.parent / name
    directory.symlink_to(directory.rename(directory.with_name("elsewhere")), target_is_directory=True)
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(distribution)


def test_parent_directory_links_and_traversal_are_rejected(distribution: Path) -> None:
    alias = distribution.parent / "alias"
    alias.symlink_to(distribution.parent, target_is_directory=True)
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(alias / _INFO)
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(distribution / ".." / _INFO)


@pytest.mark.parametrize("name,limit", [
    (_DESCRIPTOR, 65536), (f"{_INFO}/METADATA", 65536), (f"{_INFO}/RECORD", 1048576),
])
def test_oversized_metadata_is_rejected(distribution: Path, name: str, limit: int) -> None:
    path = distribution.parent / name
    path.write_bytes(path.read_bytes().ljust(limit + 1, b" "))
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(distribution)


@pytest.mark.parametrize("name", ["", "greeter", _INFO])
def test_importable_package_is_not_an_offline_source(distribution: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(distribution.parent / name))
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(distribution)


def test_total_bound_includes_multibyte_assets(distribution: Path) -> None:
    asset = distribution.parent / "greeter/message.txt"
    asset.write_bytes("æ".encode() * 32764 + b"a")
    write_record(distribution)
    assert len(read_installed_sources(distribution)) == 1
    asset.write_bytes(asset.read_bytes() + b"x")
    write_record(distribution)
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(distribution)


@pytest.mark.parametrize("name", ["", "greeter", _INFO])
def test_aliased_import_directories_are_rejected(distribution: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    alias = distribution.parent / "import-alias"
    alias.symlink_to(distribution.parent / name, target_is_directory=True)
    monkeypatch.syspath_prepend(str(alias))
    with pytest.raises(InvalidConnectorSource):
        read_installed_sources(distribution)
