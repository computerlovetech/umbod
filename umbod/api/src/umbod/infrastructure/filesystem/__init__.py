from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import (
        ContentConfig,
        InMemoryContentConfig,
        LocalContentConfig,
        S3ContentConfig,
        FilesystemConfig,
    )
    from .factory import (
        create_filesystem_namespaces,
        create_filesystem_namespace_management,
        create_namespace_group_access_patcher,
        create_filesystem_homes,
        create_filesystem_access,
        create_filesystem_browsing,
        create_filesystem_explorer,
        create_filesystem_sharing,
        create_filesystem_transactions,
        create_filesystem_creation,
        create_filesystem_uploads,
        create_access_control_driver,
        create_content_driver,
        create_namespace_driver,
        create_filesystem,
    )

__all__ = [
    "create_filesystem_namespaces",
    "create_filesystem_namespace_management",
    "create_namespace_group_access_patcher",
    "create_filesystem_homes",
    "create_filesystem_access",
    "create_filesystem_browsing",
    "create_filesystem_explorer",
    "create_filesystem_sharing",
    "create_filesystem_transactions",
    "create_filesystem_creation",
    "create_filesystem_uploads",
    "ContentConfig",
    "InMemoryContentConfig",
    "LocalContentConfig",
    "S3ContentConfig",
    "FilesystemConfig",
    "create_access_control_driver",
    "create_content_driver",
    "create_namespace_driver",
    "create_filesystem",
]

_EXPORTS: dict[str, str] = {
    "ContentConfig": ".config",
    "InMemoryContentConfig": ".config",
    "LocalContentConfig": ".config",
    "S3ContentConfig": ".config",
    "FilesystemConfig": ".config",
    "create_filesystem_namespaces": ".factory",
    "create_filesystem_namespace_management": ".factory",
    "create_namespace_group_access_patcher": ".factory",
    "create_filesystem_homes": ".factory",
    "create_filesystem_access": ".factory",
    "create_filesystem_browsing": ".factory",
    "create_filesystem_explorer": ".factory",
    "create_filesystem_sharing": ".factory",
    "create_filesystem_transactions": ".factory",
    "create_filesystem_creation": ".factory",
    "create_filesystem_uploads": ".factory",
    "create_access_control_driver": ".factory",
    "create_content_driver": ".factory",
    "create_namespace_driver": ".factory",
    "create_filesystem": ".factory",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
