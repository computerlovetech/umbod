from collections.abc import Awaitable, Callable, Sequence

from fastapi import Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.routing import Match
from starlette.types import Scope

from umbod.core.system_settings import (
    InvalidSettingsOperation,
    SettingsPermissionDenied,
    SettingsRevisionConflict,
    SettingsStorageUnavailable,
)
from umbod.rest.authentication.deps import ADMIN_AUTHORIZED_STATE_KEY

from .models import SettingsValidationIssue

_MAPPING_GUIDANCE = {
    "empty_provider_group_mappings_edit": "Supply at least one pair in add or remove.",
    "overlapping_provider_group_mappings": "Do not include the same pair in both add and remove.",
    "duplicate_provider_group_mapping": "Include each external_value and group_id pair only once.",
}


def _issue(location: Sequence[str | int], kind: str) -> SettingsValidationIssue:
    fields = location[:-1] if kind in {"extra_forbidden", "invalid_key"} else location
    message = _MAPPING_GUIDANCE.get(kind, "Invalid settings request")
    return SettingsValidationIssue(loc=list(fields), type=kind, msg=message)


def _invalid(*issues: SettingsValidationIssue) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": [issue.model_dump() for issue in issues]})


async def _http_error(request: Request, error: HTTPException) -> Response:
    if error.status_code == 400 and isinstance(error.__cause__, (ValueError, RecursionError)):
        return _invalid(_issue(["body"], "json_invalid"))
    return await http_exception_handler(request, error)


class SystemSettingsRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                if getattr(request.state, ADMIN_AUTHORIZED_STATE_KEY, False) is not True:
                    raise HTTPException(status_code=401, detail="Unauthorized")
                response = await handler(request)
            except SettingsPermissionDenied:
                response = JSONResponse(status_code=403, content={"detail": "Forbidden"})
            except SettingsRevisionConflict:
                response = JSONResponse(
                    status_code=409, content={"detail": {"code": "revision_conflict"}}
                )
            except InvalidSettingsOperation:
                response = _invalid(_issue(["body", "operations"], "invalid_settings_operation"))
            except SettingsStorageUnavailable:
                response = JSONResponse(
                    status_code=503, content={"detail": {"code": "system_settings_unavailable"}}
                )
            except RequestValidationError as error:
                response = _invalid(*(_issue(e["loc"], e["type"]) for e in error.errors()))
            except HTTPException as error:
                response = await _http_error(request, error)
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


class SettingsNamespaceRoute(SystemSettingsRoute):
    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        match, child = super().matches(scope)
        if child.get("path_params", {}).get("namespace") in {
            "internal-providers", "provider-group-mappings"
        }:
            return Match.NONE, {}
        return match, child
