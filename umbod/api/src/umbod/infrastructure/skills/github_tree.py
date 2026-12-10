from collections import defaultdict
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt, StringConstraints

from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.proxies import Model

GitObjectId = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-f0-9]{40}$")]
RelativePath = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=4096)
]

_MAX_TREE_ENTRIES = 20_000
_MAX_PATH_DEPTH = 64
_MAX_FILES = 128
_MAX_FILE_BYTES = 512 * 1024
_MAX_SNAPSHOT_BYTES = 5 * 1024 * 1024
_ENTRYPOINT = "SKILL.md"


class TreePointer(Model):
    sha: GitObjectId


class CommitMetadata(Model):
    tree: TreePointer


class ResolvedCommit(Model):
    sha: GitObjectId
    commit: CommitMetadata


class Repository(Model):
    private: StrictBool


class RepositoryIdentity(Repository):
    id: Annotated[StrictInt, Field(gt=0)]


class TreeEntry(Model):
    path: RelativePath
    type: Literal["tree"]
    mode: Literal["040000"]
    sha: GitObjectId


class BlobEntry(Model):
    path: RelativePath
    type: Literal["blob"]
    mode: Literal["100644", "100755", "120000"]
    sha: GitObjectId
    size: Annotated[StrictInt, Field(ge=0)]


class SubmoduleEntry(Model):
    path: RelativePath
    type: Literal["commit"]
    mode: Literal["160000"]
    sha: GitObjectId


Entry = Annotated[TreeEntry | BlobEntry | SubmoduleEntry, Field(discriminator="type")]


class RecursiveTree(Model):
    sha: GitObjectId
    truncated: StrictBool
    tree: list[Entry]


@dataclass(frozen=True)
class SkillTree:
    root: str
    entrypoint: BlobEntry
    support: tuple[BlobEntry, ...]


def _index(tree: RecursiveTree) -> dict[str, Entry] | SkillSourceReadFailure:
    if tree.truncated or len(tree.tree) > _MAX_TREE_ENTRIES:
        return SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    entries: dict[str, Entry] = {}
    for entry in tree.tree:
        if entry.path in entries or not _is_safe_path(entry.path):
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        entries[entry.path] = entry
    for path in entries:
        parent = path.rpartition("/")[0]
        if parent and not isinstance(entries.get(parent), TreeEntry):
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
    return entries


def _is_safe_path(path: str) -> bool:
    parts = path.split("/")
    return (
        len(parts) <= _MAX_PATH_DEPTH
        and not any(part in {"", ".", ".."} for part in parts)
        and not any(
            ord(char) < 32
            or ord(char) == 127
            or 0xD800 <= ord(char) <= 0xDFFF
            or char == "\\"
            for char in path
        )
    )


def _entrypoints(
    entries: list[Entry],
) -> dict[str, BlobEntry] | SkillSourceReadFailure:
    roots: dict[str, BlobEntry] = {}
    for entry in entries:
        parent, _, name = entry.path.rpartition("/")
        if name != _ENTRYPOINT:
            continue
        if not isinstance(entry, BlobEntry) or entry.mode == "120000":
            return SkillSourceReadFailure.INVALID_SKILL
        roots[parent] = entry
    for root in roots:
        if root and _ancestors_include(root, roots):
            return SkillSourceReadFailure.INVALID_SKILL
    return roots


def _ancestors_include(path: str, roots: dict[str, BlobEntry]) -> bool:
    while path:
        path = path.rpartition("/")[0]
        if path in roots:
            return True
    return False


def _collect_support(
    entries: list[Entry], roots: dict[str, BlobEntry]
) -> dict[str, list[BlobEntry]] | SkillSourceReadFailure:
    support: dict[str, list[BlobEntry]] = defaultdict(list)
    for entry in entries:
        if isinstance(entry, TreeEntry):
            continue
        parent, _, _ = entry.path.rpartition("/")
        while parent not in roots and parent:
            parent = parent.rpartition("/")[0]
        if parent not in roots or entry == roots[parent]:
            continue
        if not isinstance(entry, BlobEntry) or entry.mode == "120000":
            return SkillSourceReadFailure.INVALID_SKILL
        support[parent].append(entry)
    return support


def _within_limits(blobs: list[BlobEntry]) -> bool:
    return (
        len(blobs) <= _MAX_FILES
        and all(blob.size <= _MAX_FILE_BYTES for blob in blobs)
        and sum(blob.size for blob in blobs) <= _MAX_SNAPSHOT_BYTES
    )


def _directory_index(
    tree: RecursiveTree, directory: str
) -> dict[str, Entry] | SkillSourceReadFailure:
    index = _index(tree)
    if isinstance(index, SkillSourceReadFailure):
        return index
    if directory != "." and not isinstance(index.get(directory), TreeEntry):
        return SkillSourceReadFailure.DIRECTORY_NOT_FOUND
    return index


def verify_directory(
    tree: RecursiveTree, directory: str
) -> Literal[True] | SkillSourceReadFailure:
    index = _directory_index(tree, directory)
    return index if isinstance(index, SkillSourceReadFailure) else True


def plan_skills(
    tree: RecursiveTree, directory: str
) -> tuple[SkillTree, ...] | SkillSourceReadFailure:
    index = _directory_index(tree, directory)
    if isinstance(index, SkillSourceReadFailure):
        return index
    entries = [
        entry
        for path, entry in sorted(index.items())
        if directory == "." or path.startswith(f"{directory}/")
    ]
    roots = _entrypoints(entries)
    if isinstance(roots, SkillSourceReadFailure):
        return roots
    support = _collect_support(entries, roots)
    if isinstance(support, SkillSourceReadFailure):
        return support
    blobs = [*roots.values(), *(blob for files in support.values() for blob in files)]
    if not _within_limits(blobs):
        return SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    return tuple(
        SkillTree(root=root, entrypoint=entrypoint, support=tuple(support[root]))
        for root, entrypoint in roots.items()
    )
