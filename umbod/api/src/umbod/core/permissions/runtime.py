from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Protocol

from umbod.core.callers import GroupMembership
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.permissions.domain import GroupPermissionSet, supports_connector_grant


@dataclass(frozen=True)
class ConnectorCapabilityPermission:
    connector_id: str
    capability_kind: CapabilityKind
    capability_key: str


@dataclass(frozen=True, slots=True)
class ConnectorGrants:
    connector_ids: frozenset[str]
    capabilities: frozenset[ConnectorCapabilityPermission]

    def allows_sdk_capability(self, connector_id: str, kind: CapabilityKind, key: str) -> bool:
        return ConnectorCapabilityPermission(connector_id, kind, key) in self.capabilities

    @classmethod
    def from_groups(cls, grants: Iterable[GroupPermissionSet]) -> "ConnectorGrants":
        connectors: set[str] = set()
        capabilities: set[ConnectorCapabilityPermission] = set()
        for grant in grants:
            connectors.update(filter(supports_connector_grant, grant.connector_ids))
            capabilities.update(
                ConnectorCapabilityPermission(ref.connector_id, ref.capability_kind, ref.capability_key)
                for ref in grant.capabilities
            )
        return cls(frozenset(connectors), frozenset(capabilities))


@dataclass(frozen=True)
class ConnectorToolPermission:
    connector_id: str
    operation_name: str

    def as_capability(self) -> ConnectorCapabilityPermission:
        return ConnectorCapabilityPermission(
            connector_id=self.connector_id,
            capability_kind="tool",
            capability_key=self.operation_name,
        )


@dataclass
class GroupConnectorToolPermissionState:
    group_claim_fields: tuple[str, ...]
    connector_grants_by_group: dict[str, set[str]]
    capability_grants_by_group: dict[str, set[ConnectorCapabilityPermission]]


class RuntimeGroupPermissions(Protocol):
    explicitly_granted_connector_ids: Callable[[GroupMembership], set[str]]
    allowed_connector_ids: Callable[[GroupMembership], set[str]]
    allowed_tools: Callable[[GroupMembership], set[ConnectorToolPermission]]
    allowed_capabilities: Callable[[GroupMembership], set[ConnectorCapabilityPermission]]


class InMemoryGroupConnectorToolPermissions:
    explicitly_granted_connector_ids: Callable[[GroupMembership], set[str]]
    grant_connector: Callable[[str, str], None]
    grant_tool: Callable[[str, str, str], None]
    grant_capability: Callable[[str, str, CapabilityKind, str], None]
    allowed_connector_ids: Callable[[GroupMembership], set[str]]
    allowed_tools: Callable[[GroupMembership], set[ConnectorToolPermission]]
    allowed_capabilities: Callable[[GroupMembership], set[ConnectorCapabilityPermission]]
    replace_group_permissions: Callable[
        [Mapping[str, Iterable[str]], Mapping[str, Iterable[ConnectorCapabilityPermission]]],
        None,
    ]
    validate_connector_tool_change: Callable[..., None]

    def __init__(self, *, group_claim_fields: Sequence[str]) -> None:
        state = GroupConnectorToolPermissionState(
            group_claim_fields=tuple(group_claim_fields),
            connector_grants_by_group={},
            capability_grants_by_group={},
        )
        self.group_claim_fields = state.group_claim_fields
        self._state = state
        self.grant_connector = partial(_grant_connector, state)
        self.grant_tool = partial(_grant_tool, state)
        self.grant_capability = partial(_grant_capability, state)
        self.explicitly_granted_connector_ids = partial(_explicitly_granted_connector_ids, state)
        self.allowed_connector_ids = partial(_allowed_connector_ids, state)
        self.allowed_tools = partial(_allowed_tools, state)
        self.allowed_capabilities = partial(_allowed_capabilities, state)
        self.replace_group_permissions = partial(_replace_group_permissions, state)
        self.validate_connector_tool_change = partial(_validate_connector_tool_change, state)


def _grant_connector(
    state: GroupConnectorToolPermissionState, group: str, connector_id: str
) -> None:
    if supports_connector_grant(connector_id):
        state.connector_grants_by_group.setdefault(group, set()).add(connector_id)


def _grant_tool(
    state: GroupConnectorToolPermissionState, group: str, connector_id: str, operation_name: str
) -> None:
    _grant_capability(state, group, connector_id, "tool", operation_name)


def _grant_capability(
    state: GroupConnectorToolPermissionState,
    group: str,
    connector_id: str,
    capability_kind: CapabilityKind,
    capability_key: str,
) -> None:
    state.capability_grants_by_group.setdefault(group, set()).add(
        ConnectorCapabilityPermission(
            connector_id=connector_id,
            capability_kind=capability_kind,
            capability_key=capability_key,
        )
    )


def _replace_group_permissions(
    state: GroupConnectorToolPermissionState,
    connector_grants_by_group: Mapping[str, Iterable[str]],
    capability_grants_by_group: Mapping[
        str, Iterable[ConnectorCapabilityPermission | ConnectorToolPermission]
    ],
) -> None:
    state.connector_grants_by_group.clear()
    state.connector_grants_by_group.update(
        {group: set(filter(supports_connector_grant, ids)) for group, ids in connector_grants_by_group.items()}
    )
    state.capability_grants_by_group.clear()
    normalized: dict[str, set[ConnectorCapabilityPermission]] = {}
    for group, permissions in capability_grants_by_group.items():
        normalized[group] = {
            permission.as_capability()
            if isinstance(permission, ConnectorToolPermission)
            else permission
            for permission in permissions
        }
    state.capability_grants_by_group.update(normalized)


def _explicitly_granted_connector_ids(state: GroupConnectorToolPermissionState, membership: GroupMembership) -> set[str]:
    return {connector_id for group in membership.group_ids for connector_id in state.connector_grants_by_group.get(group, set())}


def _allowed_connector_ids(
    state: GroupConnectorToolPermissionState, membership: GroupMembership
) -> set[str]:
    connector_ids: set[str] = set()
    for group in membership.group_ids:
        connector_ids.update(state.connector_grants_by_group.get(group, set()))
        connector_ids.update(
            permission.connector_id
            for permission in state.capability_grants_by_group.get(group, set())
        )
    return connector_ids


def _allowed_tools(
    state: GroupConnectorToolPermissionState,
    membership: GroupMembership,
) -> set[ConnectorToolPermission]:
    return {
        ConnectorToolPermission(
            connector_id=permission.connector_id,
            operation_name=permission.capability_key,
        )
        for permission in _allowed_capabilities(state, membership)
        if permission.capability_kind == "tool"
    }


def _allowed_capabilities(
    state: GroupConnectorToolPermissionState,
    membership: GroupMembership,
) -> set[ConnectorCapabilityPermission]:
    permissions: set[ConnectorCapabilityPermission] = set()
    for group in membership.group_ids:
        permissions.update(state.capability_grants_by_group.get(group, set()))
    return permissions


def _validate_connector_tool_change(
    state: GroupConnectorToolPermissionState,
    *,
    connector_id: str,
    previous_tool_names: set[str],
    next_tool_names: set[str],
) -> None:
    removed_tool_names = previous_tool_names - next_tool_names
    granted_removed_tool_names = {
        permission.capability_key
        for permissions in state.capability_grants_by_group.values()
        for permission in permissions
        if permission.connector_id == connector_id
        and permission.capability_kind == "tool"
        and permission.capability_key in removed_tool_names
    }
    if granted_removed_tool_names:
        raise ValueError("Connector tool change would break an existing permission mapping")
