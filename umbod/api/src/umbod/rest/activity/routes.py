from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError

from umbod.core.activity.collection import ArchiveMode, CollectionReport
from umbod.core.activity.service import CollectionService
from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable
from umbod.core.telemetry.reporting import OwnerScope

from .deps import get_activity_scope, get_archive_mode, get_collection_service, require_activity_admin
from .mcp import router as mcp_router
from .models import CollectionFilters
from .report_routes import router as report_router


def _personal_id(route: APIRoute) -> str:
    return route.name


def _admin_id(route: APIRoute) -> str:
    return "admin_" + route.name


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


@collection_router.get("/collection", name="activity__collection")
async def read_collection(
    request: Request,
    owner: Annotated[OwnerScope, Depends(get_activity_scope)],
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


def _activity_router(identifier: Callable[[APIRoute], str]) -> APIRouter:
    routes = APIRouter(prefix="/activity", tags=["activity"], generate_unique_id_function=identifier)
    routes.include_router(collection_router)
    routes.include_router(report_router)
    routes.include_router(mcp_router)
    return routes


router = _activity_router(_personal_id)
admin_router = APIRouter(dependencies=[Depends(require_activity_admin)])
admin_router.include_router(_activity_router(_admin_id))
