from dataclasses import dataclass
from pathlib import Path

from umbod_sdk.connector_checks.models import ProjectContents


@dataclass(frozen=True, slots=True)
class InitRequest:
    project_directory: str
    name: str
    directory: str


@dataclass(frozen=True, slots=True)
class ProjectSnapshot:
    contents: ProjectContents
    identities: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class InitPlan:
    request: InitRequest
    original: ProjectSnapshot
    metadata: bytes
    descriptor: bytes
    source: str

    @property
    def source_path(self) -> Path:
        return Path(self.request.project_directory) / "src" / self.request.directory / "connector.py"
