from collections.abc import Awaitable, Callable
from typing import Never

from fastapi import HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.rest.authentication.deps import (
    ADMIN_AUTHORIZED_STATE_KEY,
    get_verified_access_claims,
)


from .models import (
    SourceFailureDetail,
    SourceFailureResponse,
    ValidationFailure,
    ValidationFailureResponse,
    ValidationIssue,
)


_READ_FAILURE_STATUS = {
    SkillSourceReadFailure.SOURCE_UNAVAILABLE: 502,
    SkillSourceReadFailure.UPSTREAM_RATE_LIMITED: 503,
    SkillSourceReadFailure.UPSTREAM_TIMED_OUT: 504,
}


def raise_read_failure(failure: SkillSourceReadFailure) -> Never:
    raise HTTPException(
        status_code=_READ_FAILURE_STATUS.get(failure, 422),
        detail={"code": failure.value},
    )


class SkillSourceRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                if (
                    getattr(request.state, ADMIN_AUTHORIZED_STATE_KEY, False)
                    is not True
                ):
                    raise HTTPException(status_code=401, detail="Unauthorized")
                get_verified_access_claims(request)
                response = await handler(request)
            except RequestValidationError as error:
                issues = tuple(
                    ValidationIssue(
                        path=".".join(
                            str(part)
                            for part in (
                                issue["loc"][:-1]
                                if issue["type"] == "extra_forbidden"
                                else issue["loc"]
                            )
                        )[:200],
                        code=issue["type"],
                    )
                    for issue in error.errors()[:50]
                )
                response = JSONResponse(
                    status_code=422,
                    content=ValidationFailureResponse(
                        detail=ValidationFailure(code="validation_error", issues=issues)
                    ).model_dump(mode="json"),
                )
            except HTTPException as error:
                response = JSONResponse(
                    status_code=error.status_code,
                    content={"detail": error.detail},
                    headers=error.headers,
                )
            except Exception:
                response = JSONResponse(
                    status_code=500,
                    content=SourceFailureResponse(
                        detail=SourceFailureDetail(code="internal_server_error")
                    ).model_dump(mode="json"),
                )
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle
