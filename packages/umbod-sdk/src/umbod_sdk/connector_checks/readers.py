import os
import stat
from contextlib import ExitStack
from pathlib import Path

from umbod_sdk.connector_checks.models import ProjectContents, ProjectSource
from umbod_sdk.connector_sources.assets import MAX_DRAFT_SOURCE_BYTES
from umbod_sdk.connector_sources.descriptor import DESCRIPTOR, METADATA_LIMIT, SourceDeclaration, parse_descriptor


def directory(parent: int, name: str, stack: ExitStack) -> int:
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def exists(parent: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def project_root(path: Path, stack: ExitStack) -> int:
    if os.name != "posix" or ".." in path.parts:
        raise ValueError("Use a POSIX project path without parent traversal")
    root = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    stack.callback(os.close, root)
    for part in path.absolute().parts[1:]:
        root = directory(root, part, stack)
    if exists(root, "hatch.toml"):
        raise ValueError("External hatch.toml overrides are unsupported")
    return root


def read_file(parent: int, name: str, limit: int) -> bytes:
    before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
        raise ValueError(f"{name} must be a bounded regular file without links")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=parent)
    with os.fdopen(fd, "rb", buffering=0) as stream:
        info = os.fstat(fd)
        if not os.path.samestat(before, info) or info.st_nlink != 1:
            raise ValueError(f"{name} changed during inspection")
        data = stream.read(limit + 1)
        if len(data) > limit or len(data) != info.st_size:
            raise ValueError(f"Invalid size for {name}")
        return data


def _source(src: int, item: SourceDeclaration) -> ProjectSource:
    with ExitStack() as stack:
        folder = directory(src, item.directory, stack)
        with os.scandir(folder) as entries:
            if any(entry.name not in item.files for entry in entries):
                raise ValueError(f"Undeclared files in src/{item.directory}")
        files: dict[str, str] = {}
        remaining = MAX_DRAFT_SOURCE_BYTES
        for name in item.files:
            raw = read_file(folder, name, remaining)
            remaining -= len(raw)
            files[name] = raw.decode()
        return ProjectSource(item, files)


def read_project(root: int) -> ProjectContents:
    metadata = read_file(root, "pyproject.toml", METADATA_LIMIT)
    descriptor = read_file(root, DESCRIPTOR, METADATA_LIMIT)
    declarations = parse_descriptor(descriptor)
    with ExitStack() as stack:
        src = directory(root, "src", stack)
        return ProjectContents(metadata, descriptor, tuple(_source(src, item) for item in declarations))


class FileProjectReader:
    def read(self, project: Path) -> ProjectContents:
        with ExitStack() as stack:
            return read_project(project_root(project, stack))
