from fastapi.responses import JSONResponse
from starlette._utils import get_route_path
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from umbod.rest.authentication.rest_paths import within_namespace
from umbod.rest.connectors.deletion_reviews import DELETION_REVIEWS_PREFIX
from umbod.rest.connectors.proposals import PROPOSALS_PREFIX
from umbod.rest.skills.setup_routes import SKILL_SETUP_PREFIX

from umbod.rest.connectors.portable.setup_errors import setup_not_found
from umbod.rest.connectors.portable.setup_routes import PORTABLE_SETUP_PREFIX


_PRIVATE_SETUP_PREFIXES = (
    PORTABLE_SETUP_PREFIX, PROPOSALS_PREFIX, DELETION_REVIEWS_PREFIX, SKILL_SETUP_PREFIX, "/connectors/portable/http-setup",
)


class SetupPrivacyMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not any(
            within_namespace(get_route_path(scope), f"/api/admin{prefix}")
            for prefix in _PRIVATE_SETUP_PREFIXES
        ):
            await self._app(scope, receive, send)
            return
        await self._protect_setup_response(scope, receive, send)

    async def _protect_setup_response(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        deletion_review = within_namespace(get_route_path(scope), f"/api/admin{DELETION_REVIEWS_PREFIX}")
        if deletion_review:
            headers["Content-Security-Policy"] = "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        error = setup_not_found()
        detail = (
            {"code": "not_found"}
            if deletion_review or within_namespace(get_route_path(scope), f"/api/admin{SKILL_SETUP_PREFIX}")
            else error.detail
        )
        not_found = JSONResponse({"detail": detail}, status_code=error.status_code, headers=headers)
        if get_route_path(scope).endswith("/") or (deletion_review and scope["query_string"]):
            await not_found(scope, receive, send)
            return
        replaced = False

        async def send_private(message: Message) -> None:
            nonlocal replaced
            if replaced:
                return
            if message["type"] == "http.response.start":
                if message["status"] in {401, 403, 404, 307, 308}:
                    replaced = True
                    await not_found(scope, receive, send)
                    return
                MutableHeaders(scope=message).update(headers)
            await send(message)

        await self._app(scope, receive, send_private)
