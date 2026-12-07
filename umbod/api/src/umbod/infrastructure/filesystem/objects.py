import os
import stat
from contextlib import ExitStack
from pathlib import Path

from umbod.core.filesystem import StorageFailure

from .keys import validate_key as validate_key

CHUNK_SIZE = 64 * 1024


def prepare_directory(directory: Path) -> Path:
    try:
        if directory.is_symlink():
            raise StorageFailure("Storage directory must not be a symlink")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not directory.is_dir():
            raise StorageFailure("Storage directory is not a directory")
        return directory.resolve(strict=True)
    except OSError as error:
        raise StorageFailure("Cannot prepare storage directory") from error


def open_regular(path: Path, flags: int) -> int:
    with ExitStack() as cleanup:
        descriptor = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        cleanup.callback(os.close, descriptor)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise StorageFailure("Storage object is not a regular file")
        cleanup.pop_all()
        return descriptor


def sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
