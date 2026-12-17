from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError

from umbod.core.activity.collection import ArchiveMode, CollectionReport
from umbod.core.activity.service import CollectionService
from umbod.core.telemetry.analytics import OwnedLog, TelemetryAnalyticsUnavailable

from .deps import get_archive_mode, get_collection_service, get_harness_activity_owner
from .mcp import router as mcp_router
from .models import CollectionFilters
from .report_routes import router as report_router


router = APIRouter(prefix="/activity", tags=["activity"])


class CollectionRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError:
                response = JSONResponse(status_code=422, content={"detail": "Invalid collection query"})
            except TelemetryAnalyticsUnavailable:
                response = JSONResponse(status_code=503, content={
                    "detail": {"reason": "collection_unavailable", "retryable": True},
                })
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


collection_router = APIRouter(route_class=CollectionRoute)


@collection_router.get("/collection", operation_id="activity__collection")
async def read_collection(
    request: Request,
    owner: Annotated[OwnedLog, Depends(get_harness_activity_owner)],
    service: Annotated[CollectionService, Depends(get_collection_service)],
    mode: Annotated[ArchiveMode, Depends(get_archive_mode)],
    filters: Annotated[CollectionFilters, Query()],
) -> CollectionReport:
    params = request.query_params
    if len(params.multi_items()) != len(params):
        raise RequestValidationError([])
    try:
        window = filters.window()
    except (ValidationError, OverflowError):
        raise RequestValidationError([]) from None
    return await service.get_collection(owner, window, mode, filters.signal)


router.include_router(collection_router)
router.include_router(report_router)
router.include_router(mcp_router)
