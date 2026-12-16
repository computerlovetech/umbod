from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import ConfigDict, Field, field_validator

from umbod.infrastructure.filesystem import s3_validation
from umbod.proxies import Model


class AdapterConfig(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LocalAdapterConfig(AdapterConfig):
    directory: Path

    @field_validator("directory", mode="before")
    @classmethod
    def reject_empty_directory(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            raise ValueError("Local storage directory must not be empty")
        return value


class InMemoryContentConfig(AdapterConfig):
    type: Literal["inmemory"]


class LocalContentConfig(LocalAdapterConfig):
    type: Literal["local"]


class S3ContentConfig(AdapterConfig):
    type: Literal["s3"]
    bucket: Annotated[str, s3_validation.bucket(
        invalid="Invalid S3 bucket name",
        unsupported="Unsupported S3 bucket name",
    )]
    region: Annotated[str, s3_validation.region("Invalid S3 region")]
    endpoint_url: str
    prefix: Annotated[str, s3_validation.prefix("Invalid S3 prefix")]
    addressing_style: Literal["auto", "virtual", "path"]

    @field_validator("endpoint_url")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        try:
            valid = s3_validation.valid_endpoint(value)
        except ValueError:
            raise ValueError("Invalid S3 endpoint") from None
        if not valid:
            raise ValueError("Invalid S3 endpoint")
        return value


ContentConfig = Annotated[
    Union[InMemoryContentConfig, LocalContentConfig, S3ContentConfig],
    Field(discriminator="type"),
]


class FilesystemConfig(AdapterConfig):
    content: ContentConfig
