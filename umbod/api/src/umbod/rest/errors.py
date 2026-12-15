from fastapi import Request
from fastapi.responses import JSONResponse


async def personal_internal_error(_request: Request, _exception: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={"detail": {"code": "internal_server_error", "message": "Request failed."}},
        headers={"Cache-Control": "no-store"},
    )
