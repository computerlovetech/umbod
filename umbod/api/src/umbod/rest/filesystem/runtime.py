from dataclasses import dataclass
from functools import cached_property
from typing import Annotated

from fastapi import Depends
from pydantic import TypeAdapter

from umbod.config import AppConfig
from umbod.core.filesystem import ContentDriver
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import ContentConfig, create_content_driver


@dataclass(frozen=True)
class FilesystemRestRuntime:
    settings: AppConfig
    persistence_runtime: PersistenceRuntime

    @cached_property
    def content(self) -> ContentDriver:
        config = TypeAdapter(ContentConfig).validate_python(
            self.settings.filesystem.content.model_dump(mode="python")
        )
        return create_content_driver(config)


def get_filesystem_runtime() -> FilesystemRestRuntime:
    raise RuntimeError("Filesystem REST runtime is not wired")


RequestFilesystemRuntime = Annotated[FilesystemRestRuntime, Depends(get_filesystem_runtime)]
