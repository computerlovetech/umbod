from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime, ConfigDict, Field, ValidationError

from umbod.core.callers import CallerContext
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.usage import UsageOwner, UsageSummary, resolve_usage_owner
from umbod.core.usage.models import OwnedUsageWindow
from umbod.core.usage.ports import UsageWindowReader
from umbod.core.usage.store import DatabaseUsageStore
from umbod.proxies import Model
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories

from .deps import get_activity_clock, read_all_owned
from .models import Timestamp

router = APIRouter()


class McpFilters(Model):
    model_config = ConfigDict(extra="forbid")

    start: Timestamp = Field(alias="from")
    end: Timestamp = Field(alias="to")


class McpSummary(Model):
    as_of: AwareDatetime
    summary: UsageSummary


def get_mcp_window(
    request: Request,
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    clock: Annotated[Callable[[], datetime], Depends(get_activity_clock)],
    filters: Annotated[McpFilters, Query()],
    all_owned: Annotated[bool, Depends(read_all_owned)],
) -> OwnedUsageWindow:
    owner = resolve_usage_owner(caller)
    if not isinstance(owner, UsageOwner):
        raise HTTPException(status_code=403, detail="Verified user identity is required")
    if len(request.query_params.multi_items()) != len(request.query_params):
        raise HTTPException(status_code=422, detail="Duplicate MCP query parameter")
    try:
        return OwnedUsageWindow.model_validate({
            "owner_id": owner.owner_id, "all_owned": all_owned,
            "start": filters.start, "end": filters.end, "as_of": clock(),
        })
    except (ValidationError, OverflowError):
        raise HTTPException(status_code=422, detail="Invalid MCP window") from None


def _unavailable(retryable: bool) -> HTTPException:
    return HTTPException(
        status_code=503, detail={"reason": "mcp_unavailable", "retryable": retryable},
        headers={"Cache-Control": "no-store"},
    )


async def get_mcp_window_reader(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> UsageWindowReader:
    if not factories.settings.personal_usage.enabled:
        raise _unavailable(False)
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except (PersistenceStartupError, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
        raise _unavailable(True) from None
    return DatabaseUsageStore(runtime.database)


@router.get("/mcp/summary", name="activity__mcp_summary")
async def read_mcp_summary(
    response: Response,
    window: Annotated[OwnedUsageWindow, Depends(get_mcp_window)],
    reader: Annotated[UsageWindowReader, Depends(get_mcp_window_reader)],
) -> McpSummary:
    try:
        summary = await reader.count_window(window)
    except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
        raise _unavailable(True) from None
    response.headers["Cache-Control"] = "no-store"
    return McpSummary(as_of=summary.as_of, summary=summary)
