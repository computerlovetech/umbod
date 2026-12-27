import os
import stat
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from umbod_sdk.connector_checks.models import ProjectContents
from umbod_sdk.connector_checks.readers import directory, exists, project_root, read_file, read_project
from umbod_sdk.connector_init.models import InitPlan, InitRequest, ProjectSnapshot
from umbod_sdk.connector_init.port import InitError
from umbod_sdk.connector_sources.descriptor import DESCRIPTOR, METADATA_LIMIT, validate_directory


def _identity(fd: int) -> tuple[int, int]:
    info = os.fstat(fd)
    return info.st_dev, info.st_ino


def _inspect(root: int, name: str, stack: ExitStack) -> ProjectSnapshot:
    validate_directory(name)
    identities = [_identity(root)]
    if exists(root, "src"):
        src = directory(root, "src", stack)
        identities.append(_identity(src))
        if exists(src, name):
            target = directory(src, name, stack)
            identities.append(_identity(target))
            with os.scandir(target) as entries:
                if any(entries):
                    raise InitError(f"src/{name} already contains files")
    if exists(root, DESCRIPTOR):
        contents = read_project(root)
    else:
        contents = ProjectContents(read_file(root, "pyproject.toml", METADATA_LIMIT), b"", ())
    return ProjectSnapshot(contents, tuple(identities))


def _create(parent: int, name: str, data: bytes, mode: int) -> None:
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, mode, dir_fd=parent)
    with os.fdopen(fd, "wb", buffering=0) as stream:
        if stream.write(data) != len(data):
            raise InitError(f"Incomplete write to {name}")


def _replace(root: int, name: str, expected: bytes, data: bytes) -> None:
    if data == expected:
        return
    info = os.stat(name, dir_fd=root, follow_symlinks=False)
    temporary = f".{name}.{uuid4().hex}"
    _create(root, temporary, data, stat.S_IMODE(info.st_mode) & 0o777)
    if read_file(root, temporary, METADATA_LIMIT) != data or read_file(root, name, METADATA_LIMIT) != expected:
        raise InitError(f"{name} changed during update")
    os.replace(temporary, name, src_dir_fd=root, dst_dir_fd=root)


def _prepare(parent: int, name: str, stack: ExitStack) -> int:
    if not exists(parent, name):
        os.mkdir(name, dir_fd=parent)
    return directory(parent, name, stack)


class FilesystemProjectFiles:
    def inspect(self, request: InitRequest) -> ProjectSnapshot:
        with ExitStack() as stack:
            root = project_root(Path(request.project_directory), stack)
            return _inspect(root, request.directory, stack)

    def commit(self, plan: InitPlan) -> None:
        request = plan.request
        with ExitStack() as stack:
            root = project_root(Path(request.project_directory), stack)
            if _inspect(root, request.directory, stack) != plan.original:
                raise InitError("Project changed since preview")
            src = _prepare(root, "src", stack)
            target = _prepare(src, request.directory, stack)
            _create(target, "connector.py", plan.source.encode(), 0o666)
            original = plan.original.contents
            if original.descriptor:
                _replace(root, DESCRIPTOR, original.descriptor, plan.descriptor)
            else:
                _create(root, DESCRIPTOR, plan.descriptor, 0o666)
            _replace(root, "pyproject.toml", original.metadata, plan.metadata)
            actual = read_project(root)
            if actual.metadata != plan.metadata or actual.descriptor != plan.descriptor or actual.sources[-1].files != {"connector.py": plan.source}:
                raise InitError("Project changed during initialization")
