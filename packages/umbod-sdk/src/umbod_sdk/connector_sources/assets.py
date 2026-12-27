import builtins
import keyword
import re
import sys
from collections.abc import Mapping, Sequence

from ._svg import validate_icon

MAX_DRAFT_SOURCE_BYTES = 64 * 1024
MAX_EXTRA_FILES = 15
ICON_FILENAME = "icon.svg"
_FILENAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*\.(py|txt|json)")
_DEVICE = re.compile(r"con|prn|aux|nul|(?:com|lpt)[1-9]")
_RESERVED = frozenset(name.lower() for name in (
    *keyword.kwlist, *keyword.softkwlist, *dir(builtins), *sys.builtin_module_names,
    *sys.stdlib_module_names, "connector", "umbod", "monty", "pydantic_monty",
))


def _filename_key(name: str) -> str:
    if type(name) is not str or len(name) > 64:
        raise ValueError("Invalid source filename")
    if name in ("connector.py", ICON_FILENAME):
        return name
    if not _FILENAME.fullmatch(name):
        raise ValueError("Invalid source filename")
    key = name.lower()
    stem, extension = key.split(".")
    if _DEVICE.fullmatch(stem):
        raise ValueError("Reserved device name")
    if extension == "py" and (stem.startswith("umbod_") or stem in _RESERVED):
        raise ValueError("Reserved Python module name")
    return key


def validate_file_names(names: Sequence[str]) -> None:
    if not isinstance(names, Sequence) or not 1 <= len(names) <= MAX_EXTRA_FILES + 1:
        raise ValueError("Invalid source file count")
    keys = {_filename_key(name) for name in names}
    if "connector.py" not in keys or len(keys) != len(names):
        raise ValueError("Expected unique source files including connector.py")


def _content_size(text: str) -> int:
    if type(text) is not str or len(text) > MAX_DRAFT_SOURCE_BYTES or "\0" in text:
        raise ValueError("Invalid source text")
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:
        failure = ValueError("Source must be UTF-8")
    raise failure


def validate_source_files(entry: str, files: Mapping[str, str]) -> None:
    if not isinstance(files, Mapping) or len(files) > MAX_EXTRA_FILES:
        raise ValueError("Invalid source files")
    validate_file_names(("connector.py", *files))
    size = _content_size(entry) + sum(_content_size(content) for content in files.values())
    if not entry.strip() or size > MAX_DRAFT_SOURCE_BYTES:
        raise ValueError("Expected nonblank entry and at most 64 KiB of source")
    if ICON_FILENAME in files:
        validate_icon(files[ICON_FILENAME])
