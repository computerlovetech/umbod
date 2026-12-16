from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import ConfigDict, Field, field_validator

from umbod.config.base import ConfigModel
from umbod.infrastructure.filesystem import s3_validation


class InMemoryFilesystemContentConfig(ConfigModel):
    type: Literal["inmemory"] = "inmemory"


class LocalFilesystemContentConfig(ConfigModel):
    type: Literal["local"] = "local"
    directory: Path

    @field_validator("directory", mode="before")
    @classmethod
    def validate_directory(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            raise ValueError("Filesystem content directory must not be blank")
        return value


class S3FilesystemContentConfig(ConfigModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["s3"] = "s3"
    bucket: Annotated[str, s3_validation.bucket(
        invalid="Invalid general-purpose S3 bucket name",
        unsupported="Invalid general-purpose S3 bucket name",
    )]
    region: Annotated[str, s3_validation.region("S3 region must be nonblank without whitespace")]
    endpoint_url: str
    prefix: Annotated[str, s3_validation.prefix("S3 prefix must contain canonical relative path segments")]
    addressing_style: Literal["auto", "virtual", "path"]

    @field_validator("endpoint_url")
    @classmethod
    def validate_endpoint_url(cls, value: str) -> str:
        if not s3_validation.valid_endpoint(value):
            raise ValueError("S3 endpoint must be HTTP(S) without credentials, query, or fragment")
        return value


FilesystemContentConfig = Annotated[
    Union[InMemoryFilesystemContentConfig, LocalFilesystemContentConfig, S3FilesystemContentConfig],
    Field(discriminator="type"),
]
