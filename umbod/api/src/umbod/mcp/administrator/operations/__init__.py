from ..registry import OperationRegistry
from . import bindings, connectors, deletion, discovery, downstream, exposure, github_apps, groups, interactions, namespaces, provider_group_mappings, revisions, skill_lifecycle, skill_setup, skill_sources


_OPERATIONS = (
    *discovery.OPERATIONS,
    *connectors.OPERATIONS,
    *deletion.OPERATIONS,
    *interactions.OPERATIONS,
    *downstream.OPERATIONS,
    *exposure.OPERATIONS,
    *groups.OPERATIONS,
    *provider_group_mappings.OPERATIONS,
    *namespaces.OPERATIONS,
    *skill_sources.OPERATIONS,
    *skill_setup.OPERATIONS,
    *github_apps.OPERATIONS,
    *skill_lifecycle.OPERATIONS,
)

DISCOVER = OperationRegistry("admin_discover", _OPERATIONS)
_INSPECT_VARIANTS = {"idempotency_key": skill_setup.RECOVER}
BASE_INSPECT = OperationRegistry("admin_inspect", _OPERATIONS, **_INSPECT_VARIANTS)
AUTHOR_INSPECT = OperationRegistry("admin_inspect", (*_OPERATIONS, revisions.STATUS), **_INSPECT_VARIANTS)
INSPECT = OperationRegistry("admin_inspect", (*_OPERATIONS, revisions.STATUS, revisions.COMPARE), **_INSPECT_VARIANTS)
_VARIANTS = {"delete_portable_target_binding": bindings.DELETE, "reset": provider_group_mappings.RESET}
BASE_APPLY = OperationRegistry("admin_apply", _OPERATIONS, **_VARIANTS)
AUTHOR_APPLY = OperationRegistry("admin_apply", (*_OPERATIONS, downstream.CHECK_SETUP), **_VARIANTS)
APPLY = OperationRegistry("admin_apply", (*_OPERATIONS, downstream.CHECK_SETUP, revisions.APPLY), **_VARIANTS)
