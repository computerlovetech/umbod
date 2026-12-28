from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from time import time

from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import fastmcp_request_ctx, get_access_token
from fastmcp.server.sessions import current_principal
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.context import ServerRequestContext
from pydantic import ConfigDict, ValidationError
from starlette.requests import Request

from umbod.core.callers import AuthenticationProvenance
from umbod.core.messaging.event_service import EventAccessDenied
from umbod.core.messaging.routed_events import is_event_identity_component
from umbod.mcp.auth.group_scope import McpGroupScope
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware
from umbod.mcp.auth.scoped_token import mcp_group_scope
from umbod.proxies import Model

_SUBSCRIBER = "umbod:event-subscriber"


class _Subscriber(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    principal: str
    authentication: AuthenticationProvenance
    scope: McpGroupScope


def _event_token() -> AccessToken:
    token = get_access_token()
    if token is None:
        raise EventAccessDenied()
    for component in (token.client_id, token.claims.get("iss"), token.claims.get("sub")):
        if not isinstance(component, str) or not is_event_identity_component(component):
            raise EventAccessDenied()
    for expiry in (token.expires_at, token.claims.get("exp")):
        if expiry is not None and (not isinstance(expiry, (int, float)) or not expiry > time()):
            raise EventAccessDenied()
    return token


@contextmanager
def _subscription_token(request: Request, token: AccessToken, subscriber: _Subscriber) -> Iterator[AccessToken]:
    claims = {**token.claims, _SUBSCRIBER: subscriber.model_dump(mode="json")}
    scoped = token.model_copy(update={"claims": claims})
    user = AuthenticatedUser(scoped)
    previous = request.scope.get("user")
    if not isinstance(previous, AuthenticatedUser) or previous.access_token is not token:
        raise EventAccessDenied()
    binding = auth_context_var.set(user)
    request.scope["user"] = user
    try:
        if get_access_token() is not scoped:
            raise EventAccessDenied()
        yield scoped
    finally:
        request.scope["user"] = previous
        auth_context_var.reset(binding)


class SubscriberIdentity:
    def __init__(self, snapshots: McpCallerSnapshotMiddleware) -> None:
        self._snapshots = snapshots
        self._foreground: ContextVar[AccessToken] = ContextVar("event_foreground_token")

    @asynccontextmanager
    async def foreground(self, context: ServerRequestContext[object, Request]) -> AsyncIterator[None]:
        token = _event_token()
        scoped: AbstractContextManager[AccessToken] = nullcontext(token)
        if context.method == "events/subscribe":
            principal = current_principal()
            if principal is None or context.request is None:
                raise EventAccessDenied()
            subscriber = _Subscriber(
                principal=principal, authentication=self._snapshots.event_authentication(token), scope=mcp_group_scope(token),
            )
            scoped = _subscription_token(context.request, token, subscriber)
        with scoped as caller:
            async with self._snapshots.extension_scope(context):
                binding = self._foreground.set(caller)
                try:
                    yield
                finally:
                    self._foreground.reset(binding)

    @asynccontextmanager
    async def reader(self) -> AsyncIterator[None]:
        token = _event_token()
        if fastmcp_request_ctx.get() is not None:
            if self._foreground.get(None) is not token:
                raise EventAccessDenied()
            yield
            return
        try:
            subscriber = _Subscriber.model_validate(token.claims.get(_SUBSCRIBER), extra="forbid")
        except ValidationError:
            raise EventAccessDenied() from None
        if subscriber.principal != current_principal():
            raise EventAccessDenied()
        async with self._snapshots.subscriber_scope(token, subscriber.authentication, subscriber.scope):
            yield
            _event_token()
