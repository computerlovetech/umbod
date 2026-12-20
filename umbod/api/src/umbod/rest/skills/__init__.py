from fastapi import APIRouter

from .github_app_routes import router as github_app_router
from .grant_routes import router as grant_router
from .routes import router as configuration_router
from .setup_routes import router as setup_router
from .sync_routes import router as sync_router

router = APIRouter()
router.include_router(configuration_router)
router.include_router(github_app_router)
router.include_router(setup_router)
router.include_router(sync_router)
router.include_router(grant_router)

__all__ = ["router"]
