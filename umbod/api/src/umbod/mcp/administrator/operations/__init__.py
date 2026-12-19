from ..registry import OperationRegistry
from . import connectors, deletion, discovery, downstream, exposure, groups, namespaces, revisions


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
BASE_APPLY = OperationRegistry("admin_apply", _OPERATIONS)
APPLY = OperationRegistry("admin_apply", (*_OPERATIONS, revisions.APPLY))
