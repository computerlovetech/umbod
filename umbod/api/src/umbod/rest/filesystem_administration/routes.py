from collections.abc import Awaitable, Callable
from typing import Annotated, assert_never
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from umbod.core.filesystem.errors import PolicyConflict, PolicyRevisionConflict, PolicyUnavailable
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace,
    DeleteSharedNamespace,
    NamespaceDeletionResult,
    NamespaceManagement,
    NamespaceWriteResult,
    SaveSharedNamespace,
    SaveSharedNamespaceDescription,
    SharedNamespaceView,
    UnknownNamespaceGroup,
)

from .deps import get_namespace_management


def policy_error(status: int, code: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"detail": {"code": code, "message": "Filesystem policy configuration unavailable." if status == 503 else "Filesystem policy request failed."}},
        headers={"Cache-Control": "no-store"},
    )


def _namespace_write_response(result: NamespaceWriteResult) -> SharedNamespaceView | JSONResponse:
    if isinstance(result, UnknownNamespaceGroup):
        return policy_error(422, "filesystem_policy_invalid")
    return result


class PolicyRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except PolicyRevisionConflict:
                return policy_error(409, "filesystem_policy_stale")
            except PolicyUnavailable:
                return policy_error(503, "filesystem_policy_unavailable")
            except PolicyConflict:
                return policy_error(409, "filesystem_policy_conflict")
            except RequestValidationError:
                return policy_error(422, "filesystem_policy_invalid")
            except Exception:
                return policy_error(500, "filesystem_policy_storage_failure")
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


router = APIRouter(prefix="/filesystem", tags=["filesystem-administration"], route_class=PolicyRoute)


@router.get("/namespaces")
async def list_namespaces(
    management: Annotated[NamespaceManagement, Depends(get_namespace_management)],
) -> dict[str, list[SharedNamespaceView]]:
    return {"namespaces": await management.list()}


@router.post("/namespaces", status_code=201, response_model=SharedNamespaceView)
async def create_namespace(
    command: CreateSharedNamespace,
    management: Annotated[NamespaceManagement, Depends(get_namespace_management)],
) -> SharedNamespaceView | JSONResponse:
    return _namespace_write_response(await management.create(command))


@router.put("/namespaces/{namespace_id}", response_model=SharedNamespaceView)
async def save_namespace(
    namespace_id: UUID, command: SaveSharedNamespace | SaveSharedNamespaceDescription,
    management: Annotated[NamespaceManagement, Depends(get_namespace_management)],
) -> SharedNamespaceView | JSONResponse:
    return _namespace_write_response(await management.save(namespace_id, command))


@router.delete("/namespaces/{namespace_id}", status_code=204)
async def delete_namespace(
    namespace_id: UUID, command: DeleteSharedNamespace,
    management: Annotated[NamespaceManagement, Depends(get_namespace_management)],
) -> Response:
    result = await management.delete(namespace_id, command)
    match result:
        case NamespaceDeletionResult.DELETED:
            return Response(status_code=204)
        case NamespaceDeletionResult.NOT_FOUND:
            return policy_error(404, "filesystem_namespace_not_found")
        case NamespaceDeletionResult.NOT_EMPTY:
            return policy_error(409, "filesystem_namespace_not_empty")
        case NamespaceDeletionResult.ACTIVE_UPLOADS:
            return policy_error(409, "filesystem_namespace_active_uploads")
    assert_never(result)
