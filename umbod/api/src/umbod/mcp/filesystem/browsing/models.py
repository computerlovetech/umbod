from typing import Annotated, Any, Literal, Union

from pydantic import ConfigDict, Field, TypeAdapter

from umbod.proxies import Model
from umbod.core.filesystem.browsing.exploration import (
    BrowseTarget,
    DirectoryListing,
    DirectoryTree,
    NodeInspection,
    TreeEntry,
)

from umbod.core.filesystem.namespaces import NamespaceSummary

from ..nodes.models import FilesystemNodeSummary


class FilesystemNodeInspection(NodeInspection):
    node: FilesystemNodeSummary


class FilesystemDirectoryListing(DirectoryListing):
    node: FilesystemNodeSummary
    entries: list[FilesystemNodeSummary]


class FilesystemTreeEntry(TreeEntry):
    node: FilesystemNodeSummary


class FilesystemDirectoryTree(DirectoryTree):
    node: FilesystemNodeSummary
    entries: list[FilesystemTreeEntry]


class ResolveHome(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["home"] = Field(description="Resolve the caller home directory; no target is accepted.")


class ListNamespaces(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["namespaces"] = Field(description="List your personal namespace and accessible shared namespaces; no target is accepted.")


class BrowseCommand(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target: BrowseTarget = Field(description="Select your personal root, an absolute path within personal files, or a discoverable node UUID.")


EntryLimit = Annotated[int, Field(
    ge=1, le=1000, strict=True, description="Maximum returned entries, from 1 to 1000; truncated results are indicated.",
)]


class ListSharedWithMe(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["shared_with_me"] = Field(description="List files and folders explicitly shared with you or your groups; no target is accepted.")
    max_entries: EntryLimit = 100


class BoundedBrowseCommand(BrowseCommand):
    max_entries: EntryLimit = 100


class ListDirectory(BoundedBrowseCommand):
    operation: Literal["ls"] = Field(description="List immediate directory children.")


class ReadTree(BoundedBrowseCommand):
    operation: Literal["tree"] = Field(description="Read a bounded directory tree.")
    depth: int = Field(default=2, ge=1, le=16, strict=True, description="Maximum descendant depth, from 1 to 16.")


class InspectNode(BrowseCommand):
    operation: Literal["stat"] = Field(description="Inspect one node and its breadcrumbs without reading file bytes.")


FilesystemBrowseCommand = Annotated[
    Union[ListDirectory, ReadTree, InspectNode, ResolveHome, ListNamespaces, ListSharedWithMe], Field(discriminator="operation")
]


class DirectoryListingResponse(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["ls"]
    result: FilesystemDirectoryListing


class DirectoryTreeResponse(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["tree"]
    result: FilesystemDirectoryTree


class NodeInspectionResponse(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["stat"]
    result: FilesystemNodeInspection


class HomeResponse(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["home"]
    result: FilesystemNodeInspection


class NamespaceListing(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    namespaces: list[NamespaceSummary]


class NamespaceListingResponse(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["namespaces"]
    result: NamespaceListing


class SharedListing(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: list[FilesystemNodeSummary]
    truncated: bool


class SharedListingResponse(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["shared_with_me"]
    result: SharedListing


FilesystemBrowseResponse = Annotated[
    Union[DirectoryListingResponse, DirectoryTreeResponse, NodeInspectionResponse, HomeResponse, NamespaceListingResponse, SharedListingResponse],
    Field(discriminator="operation"),
]

BROWSE_COMMAND = TypeAdapter[FilesystemBrowseCommand](FilesystemBrowseCommand)
BROWSE_RESPONSE = TypeAdapter[FilesystemBrowseResponse](FilesystemBrowseResponse)


def browse_input_schema() -> dict[str, Any]:
    schema = BROWSE_COMMAND.json_schema()
    definitions = schema["$defs"]
    schema["type"] = "object"
    schema["properties"] = {"target": definitions["ListDirectory"]["properties"]["target"]}
    return schema
