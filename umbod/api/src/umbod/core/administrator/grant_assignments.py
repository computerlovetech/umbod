from typing import Literal

from pydantic import ConfigDict

from umbod.core.filesystem.group_grants import (
    FilesystemGrantAction,
    FilesystemNamespaceResource,
    FilesystemNodeResource,
)
from umbod.core.group_grants import GrantResource
from umbod.core.permissions.grants import ConnectorCapabilityResource, ConnectorResource
from umbod.core.skills.grants import SkillResource
from umbod.proxies import Model


GrantSelection = Literal[
    "all",
    "connector",
    "connector_capability",
    "skill",
    "filesystem_node",
    "filesystem_namespace",
]


class GroupGrantAssignment[Resource: GrantResource, Action: str](Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource: Resource
    action: Action


type ExplicitGroupGrantAssignment = (
    GroupGrantAssignment[ConnectorResource, Literal["access"]]
    | GroupGrantAssignment[ConnectorCapabilityResource, Literal["use"]]
    | GroupGrantAssignment[SkillResource, Literal["use"]]
    | GroupGrantAssignment[FilesystemNodeResource, FilesystemGrantAction]
    | GroupGrantAssignment[FilesystemNamespaceResource, FilesystemGrantAction]
)


class GroupGrantAssignments(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    resource_kind: GrantSelection
    grants: tuple[ExplicitGroupGrantAssignment, ...]
