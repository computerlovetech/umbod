from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    ConnectorPermissionUpdate,
    PermissionStatus,
)
from umbod.core.skills.grants import SkillAction, SkillResource
from umbod.core.skills.models import SkillName
from umbod.proxies import Model

from .mappers import connector_permission_patch
from .schemas import UpdateGroupPermissionsApiRequest


type ExactGrantOperation = Literal["grant", "revoke"]


class SkillGrantTarget(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["skill"]
    source_id: UUID
    name: SkillName


class SkillGrantPatch(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: ExactGrantOperation
    resource: SkillGrantTarget
    action: SkillAction

    def skill(self) -> SkillResource:
        return SkillResource(
            kind=self.resource.kind,
            source_id=self.resource.source_id,
            name=self.resource.name,
        )


class ConnectorGrantTarget(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["connector"]
    connector_id: Annotated[str, Field(min_length=1)]


class CapabilityGrantTarget(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["connector_capability"]
    connector_id: Annotated[str, Field(min_length=1)]
    capability_kind: CapabilityKind
    capability_key: Annotated[str, Field(min_length=1)]


def _status(operation: ExactGrantOperation) -> PermissionStatus:
    return "enabled" if operation == "grant" else "disabled"


class ConnectorGrantPatch(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: ExactGrantOperation
    resource: ConnectorGrantTarget
    action: Literal["access"]

    def patch(self) -> ConnectorPermissionPatch:
        return ConnectorPermissionPatch(
            connectors=(
                ConnectorPermissionUpdate(
                    connector_id=self.resource.connector_id,
                    permission_status=_status(self.operation),
                ),
            ),
            capabilities=(),
        )


class CapabilityGrantPatch(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: ExactGrantOperation
    resource: CapabilityGrantTarget
    action: Literal["use"]

    def patch(self) -> ConnectorPermissionPatch:
        return ConnectorPermissionPatch(
            connectors=(),
            capabilities=(
                CapabilityPermissionUpdate(
                    capability=ConnectorCapabilityRef(
                        connector_id=self.resource.connector_id,
                        capability_kind=self.resource.capability_kind,
                        capability_key=self.resource.capability_key,
                    ),
                    permission_status=_status(self.operation),
                ),
            ),
        )


class ConnectorGrantBatch(UpdateGroupPermissionsApiRequest):
    operation: Literal["patch_connectors"]

    def patch(self) -> ConnectorPermissionPatch:
        return connector_permission_patch(self)


class NamespaceGrantTarget(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["filesystem_namespace"]
    namespace_id: UUID


class NamespaceGrantPatch(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal["set_namespace_access"]
    resource: NamespaceGrantTarget
    access: Literal["read", "read_write", "none"]
    expected_revision: Annotated[int, Field(strict=True, ge=1)]


type GroupGrantPatchRequest = (
    SkillGrantPatch
    | ConnectorGrantPatch
    | CapabilityGrantPatch
    | ConnectorGrantBatch
    | NamespaceGrantPatch
)
