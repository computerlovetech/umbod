import os
import stat
import sys
from contextlib import ExitStack
from pathlib import Path

from umbod.core.connectors.sdk.source import InvalidConnectorSource


def _import_directories() -> tuple[os.stat_result, ...]:
    directories = []
    for path in (*sys.path, os.curdir):
        try:
            info = os.stat(path or os.curdir)
        except (FileNotFoundError, NotADirectoryError):
            continue
        if stat.S_ISDIR(info.st_mode):
            directories.append(info)
    return tuple(directories)


def _check_file(info: os.stat_result, limit: int) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise InvalidConnectorSource


class AnchoredFiles:
    def __init__(self, path: Path, resources: ExitStack) -> None:
        if os.name != "posix" or os.open not in os.supports_dir_fd or os.stat not in os.supports_follow_symlinks:
            raise InvalidConnectorSource
        if not all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK", "O_NOCTTY")):
            raise InvalidConnectorSource
        if ".." in path.parts or path.anchor != "/":
            raise InvalidConnectorSource
        self._imports = _import_directories()
        self._resources = resources
        self._flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        root = self._directory(os.open(path.anchor, self._flags))
        self._parents: list[tuple[int, str, int]] = []
        for part in path.parts[1:]:
            root = self._child(root, part)
        self._directories: dict[str, int] = {"": root}

    def _directory(self, fd: int) -> int:
        self._resources.callback(os.close, fd)
        info = os.fstat(fd)
        if any(os.path.samestat(info, item) for item in self._imports):
            raise InvalidConnectorSource
        return fd

    def _child(self, parent: int, name: str) -> int:
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISDIR(before.st_mode):
            raise InvalidConnectorSource
        child = self._directory(os.open(name, self._flags, dir_fd=parent))
        if not os.path.samestat(before, os.fstat(child)):
            raise InvalidConnectorSource
        self._parents.append((parent, name, child))
        return child

    def verify_directories(self) -> None:
        for parent, name, child in self._parents:
            if not os.path.samestat(os.stat(name, dir_fd=parent, follow_symlinks=False), os.fstat(child)):
                raise InvalidConnectorSource

    def _parent(self, directory: str) -> int:
        if directory not in self._directories:
            parent, _, name = directory.rpartition("/")
            if not name or name in (".", "..") or directory.startswith("/"):
                raise InvalidConnectorSource
            self._directories[directory] = self._child(self._parent(parent), name)
        return self._directories[directory]

    def require_contents(self, directory: str, filenames: list[str]) -> None:
        with os.scandir(self._parent(directory)) as entries:
            if any(entry.name not in filenames for entry in entries):
                raise InvalidConnectorSource

    def require_absent(self, directory: str, filename: str) -> None:
        parent = self._parent(directory)
        try:
            os.stat(filename, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise InvalidConnectorSource

    def read(self, directory: str, filename: str, limit: int) -> bytes:
        if "/" in filename or filename in ("", ".", ".."):
            raise InvalidConnectorSource
        parent = self._parent(directory)
        before = os.stat(filename, dir_fd=parent, follow_symlinks=False)
        _check_file(before, limit)
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=parent)
        with os.fdopen(fd, "rb", buffering=0) as stream:
            info = os.fstat(fd)
            _check_file(info, limit)
            if not os.path.samestat(before, info):
                raise InvalidConnectorSource
            data = stream.read(limit + 1)
            after = os.fstat(fd)
            _check_file(after, limit)
            if len(data) != info.st_size or info.st_ctime_ns != after.st_ctime_ns:
                raise InvalidConnectorSource
            return data
