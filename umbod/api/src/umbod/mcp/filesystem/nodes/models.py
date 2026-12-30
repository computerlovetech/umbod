from typing import Annotated, Literal, Union

from pydantic import MISSING, AwareDatetime, ConfigDict, Field

from umbod.proxies import Model
from umbod.core.filesystem.access import CallerNodeSummary
from umbod.core.filesystem.models import DirectoryInheritance, NodeMetadata
from umbod.core.filesystem.sharing import SharingGrantSummary


class AuthorizedSharingMetadata(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    can_share: Literal[True]
    grants: tuple[SharingGrantSummary, ...]


class RestrictedSharingMetadata(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    can_share: Literal[False]


SharingMetadata = Annotated[
    Union[AuthorizedSharingMetadata, RestrictedSharingMetadata], Field(discriminator="can_share"),
]


class FilesystemViewNodeSummary(CallerNodeSummary):
    model_config = ConfigDict(frozen=True, extra="forbid")

    view_url: str | None = Field(
        description="Authenticated browser navigation URL for the Umbod file view, not a public share or download URL or an MCP resource URI; null when can_discover is false.",
    )


class FilesystemNodeSummary(FilesystemViewNodeSummary):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sharing: SharingMetadata


class FilesystemDownload(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(repr=False, description="Sensitive bearer URL for an HTTP GET without credentials.")
    expires_at: AwareDatetime = Field(description="UTC expiry. Fetch the node again for a new URL.")


class FilesystemGetNode(FilesystemNodeSummary):
    download: FilesystemDownload | MISSING = MISSING


class FilesystemCreatedDirectory(FilesystemNodeSummary):
    inheritance: DirectoryInheritance


class FilesystemNodeMetadata(NodeMetadata):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FilesystemChildren(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    nodes: list[FilesystemNodeSummary]
