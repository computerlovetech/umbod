import re
from typing import Protocol

from packaging.version import Version
from pydantic import BaseModel, ConfigDict


class ReleaseRequest(BaseModel):
    model_config = ConfigDict(frozen=True)
    release: str


class SdkVersion(BaseModel):
    model_config = ConfigDict(frozen=True)
    version: str


class ReleaseMetadataError(Exception):
    pass


class SdkReleaseMetadataReader(Protocol):
    def read(self, request: ReleaseRequest) -> SdkVersion: ...


def sdk_version_for_release(release: str) -> str:
    if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-beta\.(?:0|[1-9]\d*))?", release):
        raise ReleaseMetadataError("Target must be an immutable X.Y.Z or X.Y.Z-beta.N image release")
    return str(Version(release.replace("-beta.", "b")))
