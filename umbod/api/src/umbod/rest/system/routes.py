from typing import Annotated

from fastapi import APIRouter, Depends, Query

from messaging.models import StreamEvent
from messaging.ports import EventStream

from umbod.rest.system.dependencies import get_event_stream
from umbod.rest.system.schemas import EventListQuery, HealthResponse


router = APIRouter()


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok", service="umbod-api")


@router.get("/events")
async def list_events(
    query: Annotated[EventListQuery, Query()],
    event_stream: Annotated[EventStream | None, Depends(get_event_stream)],
) -> list[StreamEvent]:
    if event_stream is None:
        return []
    return await event_stream.list_after_types(
        query.after_sequence,
        query.limit,
        () if query.event_type is None else query.event_type,
    )
