from dataclasses import dataclass

from umbod.core.groups.models import GroupInstance
from umbod.core.groups.stores.schema import GROUP_INSTANCE_PROJECTION, GROUP_TABLE
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate, ConnectorCapabilityRef, ConnectorPermissionPatch, ConnectorPermissionPatchFailure,
    GrantTargetSnapshot,
)
from umbod.core.permissions.ports import GroupPermissionStore
from umbod.core.permissions.stores.schema import CAPABILITY_PERMISSION_CONNECTOR_ID, CAPABILITY_PERMISSION_TABLE
from umbod.core.persistence import AllFields, DatabaseSession, Equals, NoFilter, Query, ReadSession, Unordered

from .models import (
    CapabilityPermissionState, ManagedDesiredState, ManagedGroupPermissions, SetToolExposure, UpdateManagedGroupPermissions,
)


@dataclass(frozen=True)
class ConnectorAssignments:
    groups: dict[str, GroupInstance]
    grants: dict[tuple[str, str, str], str]

    def project(self, identities: set[tuple[str, str]]) -> tuple[ManagedGroupPermissions, ...]:
        keys = sorted(identities)
        return tuple(
            ManagedGroupPermissions(
                group_id=group_id, instance_id=self.groups[group_id].instance_id,
                capabilities=tuple(
                    CapabilityPermissionState(
                        capability_kind=kind, capability_key=key,
                        status="enabled" if (group_id, kind, key) in self.grants else "disabled",
                    )
                    for kind, key in keys
                ),
            )
            for group_id in sorted(self.groups)
        )

    def targets(self, desired: ManagedDesiredState) -> "ConnectorAssignments":
        groups = {op.group_id for op in desired.groups}
        for op in desired.controls:
            if isinstance(op, SetToolExposure):
                groups.update(op.policy.groups)
        keys = {
            (op.group_id, cap.capability_kind, cap.capability_key)
            for op in desired.groups for cap in op.capabilities
        }
        return ConnectorAssignments(
            {key: self.groups[key] for key in groups if key in self.groups},
            {key: self.grants[key] for key in keys if key in self.grants},
        )


async def read_assignments(session: ReadSession, connector_id: str) -> ConnectorAssignments:
    groups = await session.find_many(GROUP_TABLE, Query(NoFilter(), GROUP_INSTANCE_PROJECTION, Unordered()))
    grants = await session.find_many(CAPABILITY_PERMISSION_TABLE, Query(
        Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, connector_id), AllFields(), Unordered(),
    ))
    return ConnectorAssignments(
        {group.group_id: group for group in groups},
        {(grant.group_id, grant.capability_kind, grant.capability_key): grant.grant_id for grant in grants},
    )


class PermissionRollback(Exception):
    def __init__(self, failure: ConnectorPermissionPatchFailure) -> None:
        self.failure = failure


@dataclass(frozen=True)
class ExistingGroupChange:
    group: GroupInstance
    patch: ConnectorPermissionPatch
    targets: GrantTargetSnapshot

    @classmethod
    async def prepare(
        cls, store: GroupPermissionStore, connector_id: str, operation: UpdateManagedGroupPermissions,
    ) -> "ExistingGroupChange":
        group = GroupInstance(group_id=operation.group_id, instance_id=operation.instance_id)
        patch = ConnectorPermissionPatch((), tuple(
            CapabilityPermissionUpdate(
                ConnectorCapabilityRef(connector_id, item.capability_kind, item.capability_key), item.status,
            )
            for item in operation.capabilities
        ))
        return cls(group, patch, await store.grant_targets(patch))

    async def apply(self, session: DatabaseSession, store: GroupPermissionStore) -> bool:
        result = await store.write_existing_group_in_session(session, self.group, self.patch, self.targets)
        if isinstance(result, ConnectorPermissionPatchFailure):
            raise PermissionRollback(result)
        return result == "changed"
