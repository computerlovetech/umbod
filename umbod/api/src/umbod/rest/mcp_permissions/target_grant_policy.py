from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException

from umbod.core.administrator import AdministratorAccessDenied
from umbod.core.administrator.grants.assignments import AdministratorGrantWriteFailure
from umbod.core.administrator.grants.policy_changes import PatchResult
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable
from umbod.core.filesystem.errors import PolicyUnavailable
from umbod.core.filesystem.target_grants import FilesystemGrantConflict, InvalidFilesystemGrant
from umbod.core.group_grants.sources import GrantTargetNotFound, StaleGrantSources
from umbod.core.permissions.management import GrantRevisionConflict, InvalidGrant
from umbod.core.permissions.target_exposure import InvalidTargetExposure, TargetExposureConflict
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.target_grants import InvalidSkillGrant, SkillGrantConflict
from umbod.core.system_settings.provider_exposure import ExposureRejection
from umbod.proxies import Model
from umbod.rest.authentication.deps import ADMIN_AUTHORIZED_STATE_KEY
from umbod.rest.connectors.sdk.request_body import decode_json_object


class PatchFailure(Model):
    code: Literal[
        "group_instance_changed", "publication_not_current", "tool_exposure_revision_conflict",
        "filesystem_policy_stale", "filesystem_policy_conflict", "skill_not_published",
        "connector_not_found", "connector_capability_not_found", "filesystem_policy_unavailable",
        "storage_unavailable", "invalid_provider_key", "direct_tools_required", "unknown_group",
        "duplicate_target", "unsupported_resource_kind", "unsupported_exposure",
    ]


class GrantFailureResponse(Model):
    detail: PatchFailure | str


def patch_response(result: PatchResult | ExposureRejection) -> Response:
    if result == "applied":
        return Response(status_code=204)
    if isinstance(result, ExposureRejection):
        code = result.code
    elif result is AdministratorGrantWriteFailure.GROUP_NOT_FOUND:
        code = "group_instance_changed"
    else:
        code = result.value
    return patch_failure(code)


def patch_failure(code: str) -> JSONResponse:
    detail = PatchFailure.model_validate({"code": code})
    match detail.code:
        case "skill_not_published" | "connector_not_found" | "connector_capability_not_found":
            status = 404
        case (
            "group_instance_changed" | "publication_not_current" | "tool_exposure_revision_conflict"
            | "filesystem_policy_stale" | "filesystem_policy_conflict"
        ):
            status = 409
        case "storage_unavailable" | "filesystem_policy_unavailable":
            status = 503
        case _:
            status = 422
    return JSONResponse(
        status_code=status, content={"detail": detail.model_dump()}, headers={"Cache-Control": "no-store"},
    )


def _error_response(status: int) -> JSONResponse:
    details = {
        401: "Unauthorized",
        403: "Forbidden",
        404: "Permission target not found",
        409: "Reload permissions and repair any stale memberships before retrying",
        422: "Invalid permission grant",
        503: "Grant storage unavailable",
    }
    return JSONResponse(
        status_code=status if status in details else 500,
        content={"detail": details.get(status, "Grant request failed")},
        headers={"Cache-Control": "no-store"},
    )


class TargetGrantRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            if getattr(request.state, ADMIN_AUTHORIZED_STATE_KEY, False) is not True:
                return _error_response(401)
            try:
                if request.method == "PATCH":
                    try:
                        decode_json_object(await request.body())
                    except (ValueError, RecursionError):
                        return _error_response(422)
                response = await handler(request)
            except (
                RequestValidationError, InvalidGrant, InvalidSkillGrant,
                InvalidTargetExposure, InvalidFilesystemGrant,
            ):
                return _error_response(422)
            except GrantTargetNotFound:
                return _error_response(404)
            except (
                GrantRevisionConflict, StaleGrantSources, SkillGrantConflict,
                TargetExposureConflict, FilesystemGrantConflict,
            ):
                return _error_response(409)
            except AdministratorAccessDenied:
                return _error_response(403)
            except (
                OSError,
                PersistenceStartupError,
                PersistenceBusyError,
                PersistenceDecodingError,
                PersistenceOperationError,
                ManagedCatalogUnavailable,
                PolicyUnavailable,
            ):
                if request.method == "PATCH":
                    return patch_failure("storage_unavailable")
                return _error_response(503)
            except HTTPException as error:
                return _error_response(422 if error.status_code == 400 else error.status_code)
            except Exception:
                return _error_response(500)
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle
