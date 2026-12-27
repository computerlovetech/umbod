from pathlib import Path

from umbod_sdk.connector_checks.models import ProjectContents
from umbod_sdk.connector_checks.port import ProjectReader
from umbod_sdk.connector_sources.assets import validate_source_files
from umbod_sdk.connector_sources.project import validate_project_metadata


def validate_project(contents: ProjectContents, sdk_version: str) -> None:
    declarations = tuple(source.declaration for source in contents.sources)
    validate_project_metadata(contents.metadata, declarations, sdk_version)
    for source in contents.sources:
        files = source.files.copy()
        validate_source_files(files.pop("connector.py"), files)


class ConnectorProjectChecker:
    def __init__(self, reader: ProjectReader) -> None:
        self._reader = reader

    def check(self, project: Path, sdk_version: str) -> tuple[str, ...]:
        contents = self._reader.read(project)
        validate_project(contents, sdk_version)
        return tuple(source.declaration.directory for source in contents.sources)
