from secrets import token_urlsafe
from typing import Annotated

from pydantic import Field

from umbod.config import defaults
from umbod.config.base import ConfigModel
from umbod.infrastructure import FilesystemContentConfig, InMemoryFilesystemContentConfig


class FilesystemRuntimeConfig(ConfigModel):
    download_secret: str = Field(default_factory=token_urlsafe, repr=False, exclude=True, pattern=r"\S")
    require_mcp_file_deletion_approval: Annotated[bool, Field(strict=True)] | None = None
    preview_max_bytes: int = Field(
        default=defaults.FILESYSTEM_PREVIEW_MAX_BYTES, gt=0, le=9_007_199_254_740_991, strict=True
    )
    content: FilesystemContentConfig = Field(
        default_factory=InMemoryFilesystemContentConfig
    )
    upload_max_bytes: int = Field(
        default=defaults.FILESYSTEM_UPLOAD_MAX_BYTES, gt=0
    )
