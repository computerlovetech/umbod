from fastapi import APIRouter

from .filesystem import router as filesystem_router
from .portable_connectors import router as portable_connectors_router
from .provider_group_mappings import router as provider_group_mappings_router


def create_system_settings_router(*, filesystem_enabled: bool) -> APIRouter:
    system_settings_router = APIRouter(prefix="/system-settings", tags=["system-settings"])
    if filesystem_enabled:
        system_settings_router.include_router(filesystem_router)
    system_settings_router.include_router(portable_connectors_router)
    system_settings_router.include_router(provider_group_mappings_router)
    return system_settings_router
