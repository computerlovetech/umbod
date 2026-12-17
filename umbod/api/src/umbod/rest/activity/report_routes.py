import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from secrets import token_bytes
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError

from umbod.config.secret_derivation import derive_secret
from umbod.core.activity import reports
from umbod.core.activity.relationships import OperationLinks
from umbod.core.activity.report_snapshot import InvalidContinuation, ReportRead, ReportSnapshots
from umbod.core.telemetry.analytics import OwnedLog, TelemetryAnalyticsReader, TelemetryAnalyticsUnavailable
from umbod.core.telemetry.reporting import (
    ANY, Conversations, Dimension, Groups, Operations, OwnerScope, PageScope, Position, Selection, SnapshotExpired,
)
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.telemetry.dependencies import get_analytics_reader

from .deps import get_activity_clock, get_harness_activity_owner
from .report_models import (
    ConversationDetail, ConversationsQuery, DetailQuery, Discovery, DiscoveryQuery, OperationDetail,
    OperationsQuery, ReportQuery, Results, Summary, SummaryQuery,
)

_LOCAL_KEY = token_bytes(32)


class ReportRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except (RequestValidationError, InvalidContinuation):
                response = JSONResponse({"detail": "Invalid activity query"}, status_code=422)
            except SnapshotExpired:
                response = JSONResponse({"detail": "Activity snapshot expired"}, status_code=410)
            except TelemetryAnalyticsUnavailable:
                response = JSONResponse(
                    {"detail": {"reason": "activity_unavailable", "retryable": True}}, status_code=503,
                )
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


router = APIRouter(route_class=ReportRoute)


def get_snapshots(
    reader: Annotated[TelemetryAnalyticsReader, Depends(get_analytics_reader)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
    clock: Annotated[Callable[[], datetime], Depends(get_activity_clock)],
) -> ReportSnapshots:
    secret = factories.settings.connector_security.approval_state_key
    key = derive_secret(secret, "personal-activity-pages").encode() if secret else _LOCAL_KEY
    return ReportSnapshots(reader, key, clock)


def report_owner(request: Request, owner: Annotated[OwnedLog, Depends(get_harness_activity_owner)]) -> OwnerScope:
    params = request.query_params
    if len(params.multi_items()) != len(params):
        raise RequestValidationError([])
    return OwnerScope(owner_id=owner.owner_id)


Owner = Annotated[OwnerScope, Depends(report_owner)]
Snapshots = Annotated[ReportSnapshots, Depends(get_snapshots)]


def _selection(query: ReportQuery, owner: OwnerScope) -> Selection:
    try:
        return query.selection(owner)
    except (ValidationError, OverflowError):
        raise RequestValidationError([]) from None


def _metadata(read: ReportRead) -> dict[str, str | datetime]:
    data = read.projection
    return {
        "snapshot": read.snapshot.id, "as_of": read.snapshot.as_of,
        "coverage": "partial" if data.activities or data.points else "unavailable",
    }


@router.get("/harnesses", operation_id="activity__harnesses")
async def discover(owner: Owner, snapshots: Snapshots, query: Annotated[DiscoveryQuery, Query()]) -> Discovery:
    del query
    read = await snapshots.read(owner, "")
    return Discovery(**_metadata(read), items=reports.harnesses(read.projection.activities, read.projection.points))


def _summary(read: ReportRead, selection: Selection, query: SummaryQuery) -> Summary:
    data = read.projection
    totals = reports.totals(selection, data.activities, data.points)
    items: tuple[reports.Group, ...] = ()
    cursor = None
    if query.group_by:
        scope = PageScope(selection=selection, snapshot=read.snapshot, resource=Groups(group_by=query.group_by))
        groups = reports.groups(selection, data.activities, data.points, query.group_by)
        rows = (
            (Position(key=group.key, sort_value=0 if query.group_by == Dimension.DAY else group.totals.operations), group)
            for group in groups
        )
        items, cursor = read.page(scope, rows, query.limit, query.cursor or "")
    return Summary(**_metadata(read), window=selection.window, totals=totals, items=items, next_cursor=cursor, limit=query.limit)


@router.get("/summary", operation_id="activity__summary")
async def summary(owner: Owner, snapshots: Snapshots, query: Annotated[SummaryQuery, Query()]) -> Summary:
    selection = _selection(query, owner)
    read = await snapshots.read(owner, query.snapshot or "")
    return await asyncio.to_thread(_summary, read, selection, query)


@router.get("/operations", operation_id="activity__operations")
async def operations(
    owner: Owner, snapshots: Snapshots, query: Annotated[OperationsQuery, Query()],
) -> Results[reports.Operation]:
    selection = _selection(query, owner)
    read = await snapshots.read(owner, query.snapshot or "")
    scope = PageScope(selection=selection, snapshot=read.snapshot, resource=Operations(order=query.order))
    activities = read.projection.activities
    rows = ((Position(key=item.id, sort_value=item.event_ns), item) for item in activities if selection.matches(item))
    page, cursor = read.page(scope, rows, query.limit, query.cursor or "")
    links = OperationLinks(activities)
    return Results[reports.Operation](
        **_metadata(read), window=selection.window, items=tuple(map(links.describe, page)), next_cursor=cursor, limit=query.limit,
    )


@router.get("/operations/{operation_id}", operation_id="activity__operation")
async def operation_detail(
    operation_id: str, owner: Owner, snapshots: Snapshots, query: Annotated[DetailQuery, Query()],
) -> OperationDetail:
    read = await snapshots.read(owner, query.snapshot or "")
    activities = read.projection.activities
    for activity in activities:
        if activity.id == operation_id:
            links = OperationLinks(activities)
            return OperationDetail(
                **_metadata(read), operation=links.describe(activity), usage=reports.usage(activity),
                related_ids=links.related(operation_id),
            )
    raise HTTPException(404, "Operation not found", headers={"Cache-Control": "no-store"})


@router.get("/conversations", operation_id="activity__conversations")
async def conversations(
    owner: Owner, snapshots: Snapshots, query: Annotated[ConversationsQuery, Query()],
) -> Results[reports.Conversation]:
    selection = _selection(query, owner)
    read = await snapshots.read(owner, query.snapshot or "")
    search = Conversations(search=query.q)
    scope = PageScope(selection=selection, snapshot=read.snapshot, resource=search)
    matches = await asyncio.to_thread(reports.conversations, selection, read.projection.activities)
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    rows = (
        (Position(key=item.id, sort_value=(item.last_seen_at - epoch) // timedelta(microseconds=1)), item)
        for item in matches if search.matches(item.display_reference, item.harness.display_name)
    )
    page, cursor = read.page(scope, rows, query.limit, query.cursor or "")
    return Results[reports.Conversation](
        **_metadata(read), window=selection.window, items=page, next_cursor=cursor, limit=query.limit,
    )


@router.get("/conversations/{conversation_id}", operation_id="activity__conversation")
async def conversation_detail(
    conversation_id: str, owner: Owner, snapshots: Snapshots, query: Annotated[ReportQuery, Query()],
) -> ConversationDetail:
    selection = _selection(query, owner)
    if selection.filters.conversation_id not in (ANY, conversation_id):
        raise RequestValidationError([])
    selection = _selection(query.model_copy(update={"conversation_id": conversation_id}), owner)
    read = await snapshots.read(owner, query.snapshot or "")
    matches = await asyncio.to_thread(reports.conversations, selection, read.projection.activities)
    if not matches:
        raise HTTPException(404, "Conversation not found", headers={"Cache-Control": "no-store"})
    return ConversationDetail(**_metadata(read), window=selection.window, conversation=matches[0])
