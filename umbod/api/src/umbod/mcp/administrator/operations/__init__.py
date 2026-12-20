from ..registry import OperationRegistry
from . import bindings, connectors, deletion, discovery, downstream, exposure, groups, namespaces, revisions


_OPERATIONS = (
    *discovery.OPERATIONS,
    *connectors.OPERATIONS,
    *deletion.OPERATIONS,
    *downstream.OPERATIONS,
    *exposure.OPERATIONS,
    *groups.OPERATIONS,
    *namespaces.OPERATIONS,
)

DISCOVER = OperationRegistry("admin_discover", _OPERATIONS)
BASE_INSPECT = OperationRegistry("admin_inspect", _OPERATIONS)
AUTHOR_INSPECT = OperationRegistry("admin_inspect", (*_OPERATIONS, revisions.STATUS))
INSPECT = OperationRegistry("admin_inspect", (*_OPERATIONS, revisions.STATUS, revisions.COMPARE))
_VARIANTS = {"delete_portable_target_binding": bindings.DELETE}
BASE_APPLY = OperationRegistry("admin_apply", _OPERATIONS, **_VARIANTS)
APPLY = OperationRegistry("admin_apply", (*_OPERATIONS, revisions.APPLY), **_VARIANTS)
