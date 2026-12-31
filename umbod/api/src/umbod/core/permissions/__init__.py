from typing import TYPE_CHECKING, Any

from umbod.core.permissions.catalog import (
    CapabilityPermissionCatalog,
    CompositeConnectorToolPermissionCatalog,
)
from umbod.core.permissions.domain import (
    AssignableCapabilityPermissionTarget,
    AssignableConnectorPermissionTarget,
    AssignablePermissionTargets,
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionPatchResult,
    ConnectorPermissionUpdate,
    ConnectorToolRef,
    GroupPermissionSet,
)
from umbod.core.permissions.notifier import NoopPermissionChangeNotifier
from umbod.core.permissions.ports import (
    AssignablePermissionCatalog,
    ConnectorCapabilityPermissionCatalog,
    ExistingGroupPermissionPatcher,
    GroupPermissionReader,
    GroupPermissionStore,
    PermissionChangeNotifier,
)

if TYPE_CHECKING:
    from umbod.core.permissions.runtime import (
        ConnectorCapabilityPermission,
        ConnectorToolPermission,
        GroupConnectorToolPermissionState,
        InMemoryGroupConnectorToolPermissions,
        RuntimeGroupPermissions,
    )


_RUNTIME_EXPORTS = frozenset(
    {
        "ConnectorCapabilityPermission",
        "ConnectorToolPermission",
        "GroupConnectorToolPermissionState",
        "InMemoryGroupConnectorToolPermissions",
        "RuntimeGroupPermissions",
    }
)


def __getattr__(name: str) -> Any:
    if name in _RUNTIME_EXPORTS:
        from umbod.core.permissions import runtime

        return getattr(runtime, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AssignablePermissionCatalog",
    "AssignableCapabilityPermissionTarget",
    "AssignableConnectorPermissionTarget",
    "CapabilityPermissionCatalog",
    "AssignablePermissionTargets",
    "CapabilityPermissionUpdate",
    "CompositeConnectorToolPermissionCatalog",
    "ConnectorCapabilityPermission",
    "ConnectorCapabilityPermissionCatalog",
    "ConnectorCapabilityRef",
    "ConnectorToolPermission",
    "ConnectorPermissionPatch",
    "ConnectorPermissionPatchFailure",
    "ConnectorPermissionPatchResult",
    "ConnectorPermissionUpdate",
    "ConnectorToolRef",
    "ExistingGroupPermissionPatcher",
    "GroupConnectorToolPermissionState",
    "GroupPermissionReader",
    "GroupPermissionSet",
    "GroupPermissionStore",
    "InMemoryGroupConnectorToolPermissions",
    "NoopPermissionChangeNotifier",
    "PermissionChangeNotifier",
    "RuntimeGroupPermissions",
]
