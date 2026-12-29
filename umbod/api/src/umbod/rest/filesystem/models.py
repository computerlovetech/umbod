import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, field_validator

from umbod.proxies import Model
from umbod.core.filesystem import NodeMetadata
from umbod.core.filesystem.access import CallerNodeSummary
from umbod.core.filesystem.models import DirectoryInheritance


HTTP_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def validate_header_value(value: str) -> str:
    value.encode("latin-1")
    if any(ord(character) < 32 and character != "\t" or ord(character) == 127 for character in value):
        raise ValueError("Invalid HTTP header value")
    return value


class FilesystemNodeMetadata(NodeMetadata):
    model_config = ConfigDict(extra="forbid", frozen=True)

    def to_core_metadata(self) -> NodeMetadata:
        return NodeMetadata(content_type=self.content_type, attributes=self.attributes)


class DownloadQuery(Model):
    delivery: Literal["auto", "stream"]


class BrowseNodeQuery(Model):
    node_id: UUID


class CreateNodeRequest(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    metadata: FilesystemNodeMetadata


class CreateDirectoryRequest(CreateNodeRequest):
    inheritance: DirectoryInheritance = DirectoryInheritance.INHERIT


class CreatedDirectory(CallerNodeSummary):
    inheritance: DirectoryInheritance


class BeginUploadRequest(CreateNodeRequest):
    size_bytes: int = Field(ge=0, strict=True)

    @field_validator("metadata")
    @classmethod
    def validate_content_type(cls, metadata: FilesystemNodeMetadata) -> FilesystemNodeMetadata:
        content_type = metadata.content_type
        if isinstance(content_type, str):
            validate_header_value(content_type)
            media_type = content_type.split(";", 1)[0]
            parts = media_type.split("/")
            if content_type != content_type.strip() or len(parts) != 2 or not all(
                HTTP_TOKEN.fullmatch(part) for part in parts
            ):
                raise ValueError("Invalid upload content type")
        return metadata


class SameOriginAuthorization(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["same_origin"] = "same_origin"


class NoAuthorization(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["none"] = "none"


class SingleUploadTransfer(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["single"] = "single"
    method: Literal["PUT"] = "PUT"
    url: str = Field(repr=False)
    headers: dict[str, str] = Field(repr=False)
    authorization: SameOriginAuthorization | NoAuthorization

    @field_validator("headers")
    @classmethod
    def validate_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        for name, value in headers.items():
            if not HTTP_TOKEN.fullmatch(name):
                raise ValueError("Invalid HTTP header name")
            validate_header_value(value)
        return headers


class UnavailableUploadTransfer(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["unavailable"] = "unavailable"
    reason: Literal["expired", "completed"]


class UploadResponse(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    expires_at: datetime
    status: Literal["pending", "uploaded", "completed"]
    transfer: SingleUploadTransfer | UnavailableUploadTransfer
    complete_url: str


class ChildrenResponse(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    nodes: list[CallerNodeSummary]
