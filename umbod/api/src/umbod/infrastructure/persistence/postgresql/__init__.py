from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase
    from umbod.infrastructure.persistence.postgresql.factories import (
        open_postgresql_database,
    )

__all__ = ["PostgreSQLDatabase", "open_postgresql_database"]

_EXPORTS: dict[str, str] = {
    "PostgreSQLDatabase": ".database",
    "open_postgresql_database": ".factories",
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
