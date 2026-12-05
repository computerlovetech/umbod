from fastapi import APIRouter

from .filesystem import router as filesystem_router
from .portable_connectors import router as portable_connectors_router
from .provider_group_mappings import router as provider_group_mappings_router


def create_system_settings_router(*, filesystem: bool) -> APIRouter:
    router = APIRouter(prefix="/system-settings", tags=["system-settings"])
    if filesystem:
        router.include_router(filesystem_router)
    router.include_router(portable_connectors_router)
    router.include_router(provider_group_mappings_router)
    return router
