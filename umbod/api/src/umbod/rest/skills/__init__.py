from fastapi import APIRouter

from .routes import router as configuration_router
from .sync_routes import router as sync_router

router = APIRouter()
router.include_router(configuration_router)
router.include_router(sync_router)

__all__ = ["router"]
