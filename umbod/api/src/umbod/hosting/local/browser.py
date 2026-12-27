from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class LocalBrowserOriginMiddleware:
    def __init__(self, app: ASGIApp, site_origin: str) -> None:
        self._app = app
        self._site_origin = site_origin

    def _accepts(self, headers: Headers) -> bool:
        origins = headers.getlist("origin")
        if origins:
            return origins == [self._site_origin]
        return headers.get("sec-fetch-site", "none") in {"none", "same-origin"}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in _SAFE_METHODS
            and not self._accepts(Headers(scope=scope))
        ):
            await JSONResponse({"detail": "Browser origin not allowed"}, status_code=403)(scope, receive, send)
            return
        await self._app(scope, receive, send)
