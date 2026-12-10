from typing import TYPE_CHECKING

from fastapi import APIRouter

if TYPE_CHECKING:
    from .routes import router

__all__ = ["router"]


def __getattr__(name: str) -> APIRouter:
    if name != "router":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from .routes import router as permission_router

    globals()[name] = permission_router
    return permission_router
