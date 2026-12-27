from dataclasses import dataclass

from umbod_sdk.connector_sources.descriptor import SourceDeclaration


@dataclass(frozen=True, slots=True)
class ProjectSource:
    declaration: SourceDeclaration
    files: dict[str, str]


@dataclass(frozen=True, slots=True)
class ProjectContents:
    metadata: bytes
    descriptor: bytes
    sources: tuple[ProjectSource, ...]
