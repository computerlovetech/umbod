from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .composition import (
        create_configured_analytics_runtime,
        create_disabled_analytics_runtime,
        create_sqlite_analytics_runtime,
    )

__all__ = [
    "create_configured_analytics_runtime",
    "create_disabled_analytics_runtime",
    "create_sqlite_analytics_runtime",
]

_EXPORTS: dict[str, str] = {
    "create_configured_analytics_runtime": ".composition",
    "create_disabled_analytics_runtime": ".composition",
    "create_sqlite_analytics_runtime": ".composition",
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
