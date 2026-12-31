from typing import Annotated, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
)

from umbod.core.identity_directory.models import (
    GroupPage,
    IdentityObservation,
    ObservedGroupSearch,
)
from umbod.core.identity_directory.service import (
    IdentityObservationService,
    ObservedGroupSearchService,
)

from .users import router as users_router
from .deps import (
    capture_observation,
    get_observation_service,
    get_observed_group_search,
)

personal_router = APIRouter()
admin_router = APIRouter(prefix="/identity-directory")
admin_router.include_router(users_router)


@personal_router.post("/identity-observations", status_code=204)
async def observe_identity(
    request: Request,
    background_tasks: BackgroundTasks,
    observation: Annotated[Optional[IdentityObservation], Depends(capture_observation)],
    service: Annotated[IdentityObservationService, Depends(get_observation_service)],
) -> Response:
    if await request.body():
        raise HTTPException(status_code=422, detail="Request body is not allowed")
    if observation is not None:
        background_tasks.add_task(service.observe_best_effort, observation)
    return Response(status_code=204)


@admin_router.get("/groups", response_model=GroupPage)
async def search_groups(
    search: Annotated[ObservedGroupSearch, Query()],
    service: Annotated[ObservedGroupSearchService, Depends(get_observed_group_search)],
) -> GroupPage:
    return await service.search(search)
