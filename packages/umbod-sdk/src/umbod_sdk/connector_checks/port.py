from pathlib import Path
from typing import Protocol

from umbod_sdk.connector_checks.models import ProjectContents


class ProjectReader(Protocol):
    def read(self, project: Path) -> ProjectContents: ...
