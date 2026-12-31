from dataclasses import dataclass
from itertools import batched

from pydantic import TypeAdapter

from umbod.core.groups.models import GroupInstance
from umbod.core.groups.stores.schema import GROUP_ID, GROUP_INSTANCE_PROJECTION, GROUP_TABLE
from umbod.core.permissions.domain import (
    ConnectorPermissionPatch, ConnectorPermissionPatchFailure, GroupExposureUpdate,
    GrantTargetSnapshot,
)
from umbod.core.permissions.ports import GroupPermissionStore
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID, CAPABILITY_PERMISSION_TABLE, CAPABILITY_PERMISSION_TARGET_ID,
    CAPABILITY_PERMISSION_TARGET_KIND, CONNECTOR_PERMISSION_CONNECTOR_ID, CONNECTOR_PERMISSION_GROUP_ID,
    CONNECTOR_PERMISSION_GROUP_ID_PROJECTION, CONNECTOR_PERMISSION_TABLE,
)
from umbod.core.persistence import AllFields, AllOf, DatabaseSession, Equals, NoFilter, OneOf, Query, ReadSession, Unordered
from umbod.core.system_settings.provider_exposure import ExposureRejection, revise_exposure, save_provider_state
from umbod.core.system_settings.store import read_settings_in_session
from umbod.core.tool_exposure import ExposureState, ProviderKey

from .models import CapabilityPermissionState, ConnectorDesiredState, ManagedGroupPermissions
from .results import ConfigurationRejected, rejected


_PROVIDER_KEY = TypeAdapter(ProviderKey)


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


@dataclass(frozen=True)
class AssignmentTargets(ConnectorAssignments):
    connectors: frozenset[str]


async def read_assignment_targets(
    session: ReadSession, connector_id: str, desired: ConnectorDesiredState,
) -> AssignmentTargets:
    selected = {
        (op.group_id, cap.capability_kind, cap.capability_key)
        for op in desired.groups for cap in op.patch.capabilities
    }
    groups = {}
    grants = {}
    connectors = set()
    for batch in batched(desired.groups, 200):
        ids = tuple(op.group_id for op in batch)
        rows = await session.find_many(GROUP_TABLE, Query(OneOf(GROUP_ID, ids), GROUP_INSTANCE_PROJECTION, Unordered()))
        groups.update((row.group_id, row) for row in rows)
        if selected:
            capabilities = await session.find_many(CAPABILITY_PERMISSION_TABLE, Query(
                AllOf((Equals(CAPABILITY_PERMISSION_TARGET_KIND, "group"), Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, connector_id),
                       OneOf(CAPABILITY_PERMISSION_TARGET_ID, ids))), AllFields(), Unordered(),
            ))
            for item in capabilities:
                key = item.target_id, item.capability_kind, item.capability_key
                if key in selected:
                    grants[key] = item.grant_id
        whole = tuple(op.group_id for op in batch if op.patch.connectors)
        if whole:
            assigned = await session.find_many(CONNECTOR_PERMISSION_TABLE, Query(
                AllOf((Equals(CONNECTOR_PERMISSION_CONNECTOR_ID, connector_id), OneOf(CONNECTOR_PERMISSION_GROUP_ID, whole))),
                CONNECTOR_PERMISSION_GROUP_ID_PROJECTION, Unordered(),
            ))
            connectors.update(item.group_id for item in assigned)
    return AssignmentTargets(groups, grants, frozenset(connectors))


async def read_assignments(session: ReadSession, connector_id: str) -> ConnectorAssignments:
    groups = await session.find_many(GROUP_TABLE, Query(NoFilter(), GROUP_INSTANCE_PROJECTION, Unordered()))
    grants = await session.find_many(CAPABILITY_PERMISSION_TABLE, Query(
        AllOf((Equals(CAPABILITY_PERMISSION_TARGET_KIND, "group"), Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, connector_id))),
        AllFields(), Unordered(),
    ))
    return ConnectorAssignments(
        {group.group_id: group for group in groups},
        {(grant.target_id, grant.capability_kind, grant.capability_key): grant.grant_id for grant in grants},
    )


class PermissionRollback(Exception):
    def __init__(self, failure: ConnectorPermissionPatchFailure) -> None:
        self.rejection = rejected(failure.value, "Group assignment rejected. Inspect group grants and connector configuration.")


@dataclass(frozen=True)
class ExistingGroupChange:
    group: GroupInstance
    patch: ConnectorPermissionPatch
    targets: GrantTargetSnapshot


@dataclass(frozen=True)
class GroupChanges:
    assignments: tuple[ExistingGroupChange, ...]
    exposures: tuple[tuple[str, GroupExposureUpdate], ...]

    @classmethod
    async def prepare(
        cls, store: GroupPermissionStore, desired: ConnectorDesiredState, targets: AssignmentTargets,
    ) -> "GroupChanges | ConfigurationRejected":
        assignments = []
        exposures = []
        for operation in desired.groups:
            group = GroupInstance(group_id=operation.group_id, instance_id=operation.instance_id)
            if targets.groups.get(group.group_id) != group:
                return rejected("group_instance_changed", "Group registration changed")
            batch = operation.patch.permissions()
            patch = ConnectorPermissionPatch(batch.connectors, batch.capabilities)
            assignments.append(ExistingGroupChange(group, patch, await store.grant_targets(patch)))
            exposures.extend((group.group_id, item) for item in batch.exposures)
        return cls(tuple(assignments), tuple(exposures))

    async def apply(self, session: DatabaseSession, store: GroupPermissionStore, *, direct_only: bool) -> bool:
        changed = False
        for change in self.assignments:
            result = await store.write_existing_group_in_session(session, change.group, change.patch, change.targets)
            if isinstance(result, ConnectorPermissionPatchFailure):
                raise PermissionRollback(result)
            changed |= result == "changed"
        if self.exposures:
            changed |= await self._apply_exposure(session, direct_only=direct_only)
        return changed

    async def _apply_exposure(self, session: DatabaseSession, *, direct_only: bool) -> bool:
        first = self.exposures[0][1]
        key = first.provider_key
        if first.connector_id.startswith("internal:") or not _PROVIDER_KEY.validator.isinstance_python(key):
            raise PermissionRollback(ConnectorPermissionPatchFailure.INVALID_PROVIDER_KEY)
        settings = await read_settings_in_session(session)
        current = settings.provider_exposure.get(key, ExposureState.direct())
        policy = current.policy
        for group_id, update in self.exposures:
            if direct_only and update.mode not in ("direct", "inherit"):
                raise PermissionRollback(ConnectorPermissionPatchFailure.DIRECT_TOOLS_REQUIRED)
            policy = policy.with_group_override(group_id, update.mode)
        updated = revise_exposure(current, first.expected_revision, policy)
        if isinstance(updated, ExposureRejection):
            raise PermissionRollback(ConnectorPermissionPatchFailure(updated.code))
        if updated == current:
            return False
        await save_provider_state(session, settings, key, updated)
        return True
