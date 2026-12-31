from time import time

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import get_context
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from starlette.requests import Request

from umbod.mcp.auth.membership import DeniedManagedGrants, restricted_mcp_grants
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST, current_request_connector_scope


class SdkRequestCaller:
    def __init__(self, server: FastMCP) -> None:
        self._server = server

    def current_token(self) -> AccessToken | None:
        if current_request_connector_scope() or self._server.auth is None:
            return None
        try:
            context = get_context()
        except RuntimeError:
            return None
        if context.fastmcp is not self._server or context.is_background_task:
            return None
        message = context.request_context
        request = message.request if message is not None else None
        if not isinstance(request, Request) or request.scope.get(CONNECTOR_SCOPED_HTTP_REQUEST):
            return None
        user = request.scope.get("user")
        if not isinstance(user, AuthenticatedUser) or not isinstance(user.access_token, AccessToken):
            return None
        token = user.access_token
        if (
            (token.expires_at is not None and token.expires_at <= time())
            or isinstance(restricted_mcp_grants(self._server, token), DeniedManagedGrants)
        ):
            return None
        return token
