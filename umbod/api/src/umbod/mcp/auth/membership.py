from asyncio import current_task
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum, auto
from re import fullmatch
from typing import Any, Protocol

from fastmcp import FastMCP
from fastmcp.exceptions import AuthorizationError
from fastmcp.server.auth import AccessToken
from fastmcp.server.dependencies import fastmcp_request_ctx, get_access_token, get_context
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.context import ServerRequestContext
from starlette.requests import Request

from umbod.core.callers import AuthenticationProvenance, CallerSnapshot, GroupMembership, LegacyGroupClaimPolicy
from umbod.core.callers.groups import resolve_legacy_group_membership
from umbod.core.callers.membership import GroupMembershipResolver, MembershipRuleAvailability
from umbod.core.group_grants.authorization import (
    GrantAuthorizationContext, InvalidManagedCredential, authorize_in_session, ensure_unexpired,
)
from umbod.core.filesystem.activation import filesystem_activation
from umbod.core.group_grants.registry import GrantTargetRegistry, ManagedCredential
from umbod.core.identity.sdk import SDK_PERMISSION_ID_PATTERN
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.authority import (
    ConnectorGrantSnapshot, ConnectorProjectionUnavailable, connector_snapshot_for_caller, connector_snapshot_in_session,
)
from umbod.core.persistence import Database
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, is_managed_access_token, verified_managed_credential
from umbod.mcp.auth.caller import authentication_provenance_for_token, caller_context_from_access_token
from umbod.mcp.auth.group_scope import AllMcpGroups, McpGroupScope, restrict_group_membership
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.auth.scoped_token import mcp_group_scope, resolve_mcp_groups


@dataclass(frozen=True, slots=True)
class DeniedManagedGrants:
    capabilities: tuple[()] = ()
    tools: tuple[()] = ()


_EMPTY_MANAGED_GRANTS = DeniedManagedGrants()
_MANAGED_PROTOCOL_METHODS = frozenset({"initialize", "server/discover", "ping"})
_SKILLS_METHODS = frozenset({"skills/list", "skills/get"})
_MANAGED_NOTIFICATIONS = frozenset({"notifications/initialized", "notifications/cancelled"})
_MIXED_CAPABILITY_METHODS = frozenset({
    "tools/list", "tools/call", "resources/list", "resources/templates/list", "resources/read",
})
_MANAGED_CAPABILITY_METHODS = _MIXED_CAPABILITY_METHODS | {"prompts/list", "prompts/get"}


type MessageGrants = tuple[GrantAuthorizationContext, ConnectorGrantSnapshot | DeniedManagedGrants]


@dataclass(frozen=True, slots=True)
class MessageGrantReader:
    database: Database
    registry: GrantTargetRegistry

    async def read_for_caller(self, caller: CallerSnapshot) -> ConnectorGrantSnapshot | None:
        async with self.database.read_session() as session:
            return await connector_snapshot_for_caller(session, caller, registry=self.registry)

    async def read_for_credential(
        self, credential: ManagedCredential, *, connectors: bool, mixed: bool,
    ) -> MessageGrants:
        snapshot: ConnectorGrantSnapshot | DeniedManagedGrants = _EMPTY_MANAGED_GRANTS
        async with self.database.read_session() as session:
            domains = self.registry.adapter(credential.target).policy.domains
            if connectors and "connectors" in domains:
                try:
                    context, snapshot = await connector_snapshot_in_session(session, credential, registry=self.registry)
                except ConnectorProjectionUnavailable as error:
                    if not mixed and not (
                        "filesystem" in domains
                        and (await filesystem_activation(session, credential.target, registry=self.registry))[0]
                    ):
                        raise
                    context = error.context
            else:
                context = await authorize_in_session(session, credential, registry=self.registry)
        ensure_unexpired(context)
        return context, snapshot


class GroupMembershipRulesSource(Protocol):
    async def capture(self) -> GroupMembershipResolver: ...


class McpAccessTokenAvailability(Enum):
    UNAVAILABLE = auto()


class _PolicyState(Enum):
    UNINITIALIZED = auto()


class _ConnectorFallback(Enum):
    GROUP_ONLY = auto()


type _BoundConnectors = ConnectorGrantSnapshot | DeniedManagedGrants | _ConnectorFallback


def _discoverable_capabilities(
    grants: _BoundConnectors,
    ask: frozenset[ConnectorInvocationPolicyKey] | _PolicyState,
) -> tuple[ConnectorCapabilityRef, ...]:
    if not isinstance(grants, ConnectorGrantSnapshot) or ask is _PolicyState.UNINITIALIZED:
        return ()
    if not ask:
        return grants.capabilities
    return tuple(
        ref for ref in grants.capabilities
        if ref.capability_kind != "tool" or ConnectorInvocationPolicyKey(
            "sdk" if fullmatch(SDK_PERMISSION_ID_PATTERN, ref.connector_id) else "downstream_mcp",
            ref.connector_id, ref.capability_key,
        ) not in ask
    )


@dataclass
class _VerifiedMessageCaller:
    wire_message: object
    access_token: AccessToken = field(repr=False)
    snapshot: CallerSnapshot | GrantAuthorizationContext
    active: bool
    connectors: _BoundConnectors
    discovery: tuple[ConnectorCapabilityRef, ...]


def _wire_message() -> ServerRequestContext[Any, Any] | None:
    context = fastmcp_request_ctx.get()
    return context._srctx if context is not None and context.session is not None else None


def _managed_request(message: ServerRequestContext[Any, Any], token: AccessToken) -> bool:
    return (
        message.request_id is not None and "task" not in (message.params or {})
        and isinstance(message.request, Request)
        and isinstance(user := message.request.scope.get("user"), AuthenticatedUser)
        and user.access_token is token
    )


def _is_foreground_operation(server: FastMCP, *, direct_extension: bool) -> bool:
    try:
        context = get_context()
    except RuntimeError:
        return direct_extension
    return context.fastmcp is server and not context.is_background_task


class McpCallerSnapshotMiddleware(Middleware):
    def __init__(
        self, server: FastMCP, source: GroupMembershipRulesSource,
        grants: MessageGrantReader,
    ) -> None:
        self._server = server
        self._source = source
        self._grants = grants
        self._ask: frozenset[ConnectorInvocationPolicyKey] | _PolicyState = _PolicyState.UNINITIALIZED
        self._subscriber: ContextVar[_VerifiedMessageCaller] = ContextVar("mcp_event_subscriber")
        self._caller: ContextVar[_VerifiedMessageCaller] = ContextVar("mcp_verified_message_caller")

    @property
    def registry(self) -> GrantTargetRegistry:
        return self._grants.registry

    async def _human_connectors(self, snapshot: CallerSnapshot) -> ConnectorGrantSnapshot | _ConnectorFallback:
        if not snapshot.direct_grants_allowed:
            return _ConnectorFallback.GROUP_ONLY
        try:
            grants = await self._grants.read_for_caller(snapshot)
            return grants if grants is not None else _ConnectorFallback.GROUP_ONLY
        except Exception:
            raise AuthorizationError("Connector permissions are unavailable") from None

    def replace_ask_policies(self, keys: frozenset[ConnectorInvocationPolicyKey]) -> None:
        self._ask = keys

    async def on_message(self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]) -> Any:
        if context.type == "request" and context.method in {
            "events/list", "events/poll", "events/subscribe", "events/unsubscribe",
        }:
            return await call_next(context)
        access_token = get_access_token()
        if access_token is None or not _is_foreground_operation(self._server, direct_extension=False):
            return await call_next(context)
        wire_message = _wire_message()
        if self.current(access_token) is not None:
            return await call_next(context)
        if is_managed_access_token(self._server.auth, access_token):
            if context.type == "notification":
                return await call_next(context) if context.method in _MANAGED_NOTIFICATIONS else None
            if context.method in _MANAGED_PROTOCOL_METHODS:
                return await call_next(context)
            if context.method not in _MANAGED_CAPABILITY_METHODS | _SKILLS_METHODS or getattr(context.message, "task", None) is not None:
                raise AuthorizationError("MCP request is unavailable to managed credentials")
            if wire_message is None or wire_message.method != context.method or not _managed_request(wire_message, access_token):
                raise AuthorizationError("MCP request authorization is unavailable")
            if context.method in _SKILLS_METHODS:
                return await call_next(context)
            skills_only = context.method == "resources/read" and str(context.message.uri).startswith("skill://")
            grants = await self._authorize(access_token, context.method, connectors=not skills_only)
            with self._bind(wire_message, access_token, *grants):
                return await call_next(context)
        async with self._human_scope(wire_message, access_token, connectors=context.method in _MANAGED_CAPABILITY_METHODS):
            return await call_next(context)

    @asynccontextmanager
    async def skills_scope(self, message: ServerRequestContext[Any, Any], method: str) -> AsyncIterator[None]:
        token = get_access_token()
        if token is None or not is_managed_access_token(self._server.auth, token):
            yield
            return
        if (
            message is not _wire_message() or message.method != method or method not in _SKILLS_METHODS
            or not _managed_request(message, token)
            or not _is_foreground_operation(self._server, direct_extension=True)
        ):
            raise AuthorizationError("MCP request authorization is unavailable")
        with self._bind(message, token, *await self._authorize(token, method, connectors=False)):
            yield

    def event_authentication(self, token: AccessToken) -> AuthenticationProvenance:
        return self._event_authentication(self._server.auth, token)

    @staticmethod
    def _event_authentication(provider: object, token: AccessToken) -> AuthenticationProvenance:
        if isinstance(provider, SingleTestUserOAuthProvider) and provider.is_test_bearer(token):
            raise AuthorizationError("MCP request authorization is unavailable")
        provenance = authentication_provenance_for_token(provider, token)
        if provenance not in {AuthenticationProvenance.UPSTREAM_VERIFIED, AuthenticationProvenance.LOCAL_TEST}:
            raise AuthorizationError("MCP request authorization is unavailable")
        return provenance

    @asynccontextmanager
    async def subscriber_scope(
        self, token: AccessToken, provenance: AuthenticationProvenance, scope: McpGroupScope,
    ) -> AsyncIterator[None]:
        if fastmcp_request_ctx.get() is not None or token.token or get_access_token() is not token:
            raise AuthorizationError("MCP subscriber authorization is unavailable")
        provider = self._server.auth
        if isinstance(provider, PublicManagedMultiAuth):
            provider = provider.subscriber_provider(token)
        if self._event_authentication(provider, token) is not provenance:
            raise AuthorizationError("MCP subscriber authorization is unavailable")
        if provenance is AuthenticationProvenance.LOCAL_TEST:
            yield
            return
        snapshot = await self._event_snapshot(token, provenance, scope)
        connectors = await self._human_connectors(snapshot)
        subscriber = _VerifiedMessageCaller(
            current_task(), token, snapshot, True, connectors, _discoverable_capabilities(connectors, frozenset()),
        )
        binding = self._subscriber.set(subscriber)
        try:
            yield
        finally:
            subscriber.active = False
            self._subscriber.reset(binding)

    @asynccontextmanager
    async def extension_scope(self, message: object) -> AsyncIterator[None]:
        token = get_access_token()
        if (
            token is None or message is None or _wire_message() is not message
            or not _is_foreground_operation(self._server, direct_extension=False)
        ):
            raise AuthorizationError("MCP request authorization is unavailable")
        provenance = self.event_authentication(token)
        if provenance is AuthenticationProvenance.LOCAL_TEST:
            yield
            return
        snapshot = await self._event_snapshot(token, provenance, mcp_group_scope(token))
        with self._bind(message, token, snapshot, await self._human_connectors(snapshot)):
            yield

    async def _event_snapshot(
        self, token: AccessToken, provenance: AuthenticationProvenance, scope: McpGroupScope,
    ) -> CallerSnapshot:
        rules = await self._source.capture()
        if rules.overrides is MembershipRuleAvailability.UNAVAILABLE:
            raise SettingsStorageUnavailable()
        groups = restrict_group_membership(rules.resolve_verified(token.claims), scope)
        if not isinstance(scope, AllMcpGroups) and not groups.group_ids:
            raise AuthorizationError("MCP subscriber authorization is unavailable")
        return CallerSnapshot(
            caller=caller_context_from_access_token(token, provenance), groups=groups,
            direct_grants_allowed=isinstance(scope, AllMcpGroups),
        )

    @asynccontextmanager
    async def _human_scope(self, message: object, token: AccessToken, *, connectors: bool) -> AsyncIterator[None]:
        provenance = authentication_provenance_for_token(self._server.auth, token)
        if provenance is not AuthenticationProvenance.UPSTREAM_VERIFIED:
            yield
            return
        rules = await self._source.capture()
        snapshot = CallerSnapshot(
            caller=caller_context_from_access_token(token, provenance),
            groups=resolve_mcp_groups(rules, token),
            direct_grants_allowed=isinstance(mcp_group_scope(token), AllMcpGroups),
        )
        grants = await self._human_connectors(snapshot) if connectors else _ConnectorFallback.GROUP_ONLY
        with self._bind(message, token, snapshot, grants):
            yield

    @contextmanager
    def _bind(
        self, message: object, token: AccessToken, snapshot: CallerSnapshot | GrantAuthorizationContext,
        connectors: _BoundConnectors,
    ) -> Iterator[None]:
        ask = self._ask if isinstance(snapshot, GrantAuthorizationContext) else frozenset()
        caller = _VerifiedMessageCaller(
            message, token, snapshot, active=True, connectors=connectors,
            discovery=_discoverable_capabilities(connectors, ask),
        )
        binding = self._caller.set(caller)
        try:
            yield
        finally:
            caller.active = False
            self._caller.reset(binding)

    async def _authorize(self, token: AccessToken, method: str, *, connectors: bool) -> MessageGrants:
        provider = self._server.auth
        credential = verified_managed_credential(provider, token)
        denial = AuthorizationError("Managed capability permissions are unavailable")
        if (
            credential is None or not isinstance(provider, PublicManagedMultiAuth)
            or self._grants.registry is not provider.registry
        ):
            raise denial
        try:
            grants = await self._grants.read_for_credential(
                credential, connectors=connectors, mixed=method == "resources/list",
            )
        except Exception:
            grants = None
        if grants is None:
            raise denial
        context, snapshot = grants
        if (
            not isinstance(context, GrantAuthorizationContext) or context.credential != credential
            or context.sources.target != credential.target
        ):
            raise denial
        if isinstance(snapshot, ConnectorGrantSnapshot):
            if not connectors or snapshot.target != credential.target or snapshot.memberships != context.sources.groups:
                raise denial
        elif not isinstance(snapshot, DeniedManagedGrants) or (connectors and method not in _MIXED_CAPABILITY_METHODS):
            raise denial
        return grants

    def current(self, access_token: AccessToken) -> CallerSnapshot | GrantAuthorizationContext | None:
        binding = self._current_binding(access_token)
        return binding.snapshot if binding else None

    def _current_binding(self, access_token: AccessToken) -> _VerifiedMessageCaller | None:
        subscriber = self._subscriber.get(None)
        if (
            subscriber is not None
            and subscriber.active
            and subscriber.access_token is access_token
            and subscriber.wire_message is current_task()
            and fastmcp_request_ctx.get() is None
            and get_access_token() is access_token
        ):
            return subscriber
        caller = self._caller.get(None)
        if (
            caller is not None
            and caller.active
            and caller.wire_message is (wire := _wire_message())
            and caller.access_token is access_token
            and get_access_token() is access_token
            and _is_foreground_operation(self._server, direct_extension=False)
        ):
            if isinstance(caller.snapshot, GrantAuthorizationContext):
                if wire is None or not _managed_request(wire, access_token):
                    return None
                try:
                    ensure_unexpired(caller.snapshot)
                    if verified_managed_credential(self._server.auth, access_token) != caller.snapshot.credential:
                        return None
                except InvalidManagedCredential:
                    return None
            elif authentication_provenance_for_token(self._server.auth, access_token) is not caller.snapshot.caller.authentication:
                return None
            return caller
        return None

    def human_connectors(self, token: AccessToken) -> ConnectorGrantSnapshot | None:
        binding = self._current_binding(token)
        if binding is None or not isinstance(binding.snapshot, CallerSnapshot):
            return None
        return binding.connectors if isinstance(binding.connectors, ConnectorGrantSnapshot) else None

    def connectors(self, token: AccessToken) -> ConnectorGrantSnapshot | DeniedManagedGrants:
        binding = self._current_binding(token)
        if binding is None or not isinstance(binding.snapshot, GrantAuthorizationContext):
            return _EMPTY_MANAGED_GRANTS
        return binding.connectors if isinstance(binding.connectors, ConnectorGrantSnapshot) else _EMPTY_MANAGED_GRANTS


def _current_snapshot(server: FastMCP, access_token: AccessToken) -> CallerSnapshot | GrantAuthorizationContext | None:
    middleware: McpCallerSnapshotMiddleware | None = getattr(server, "caller_snapshot_middleware", None)
    if middleware is None:
        return None
    return middleware.current(access_token)


def verified_grant_context(server: FastMCP, token: AccessToken) -> GrantAuthorizationContext | None:
    snapshot = _current_snapshot(server, token)
    return snapshot if isinstance(snapshot, GrantAuthorizationContext) else None


def verified_mcp_caller(server: FastMCP, access_token: AccessToken) -> CallerSnapshot | None:
    snapshot = _current_snapshot(server, access_token)
    return snapshot if isinstance(snapshot, CallerSnapshot) else None


def restricted_mcp_grants(
    server: FastMCP, access_token: AccessToken | McpAccessTokenAvailability,
) -> ConnectorGrantSnapshot | DeniedManagedGrants | None:
    if not isinstance(server.auth, PublicManagedMultiAuth):
        return None
    if access_token is McpAccessTokenAvailability.UNAVAILABLE:
        return _EMPTY_MANAGED_GRANTS
    if not is_managed_access_token(server.auth, access_token):
        provenance = authentication_provenance_for_token(server.auth, access_token)
        return _EMPTY_MANAGED_GRANTS if provenance is AuthenticationProvenance.UNAVAILABLE else None
    middleware: McpCallerSnapshotMiddleware | None = getattr(server, "caller_snapshot_middleware", None)
    return middleware.connectors(access_token) if middleware is not None else _EMPTY_MANAGED_GRANTS


def connector_mcp_grants(
    server: FastMCP, access_token: AccessToken | McpAccessTokenAvailability,
) -> ConnectorGrantSnapshot | DeniedManagedGrants | None:
    middleware: McpCallerSnapshotMiddleware | None = getattr(server, "caller_snapshot_middleware", None)
    if middleware is not None and isinstance(access_token, AccessToken):
        human = middleware.human_connectors(access_token)
        if human is not None:
            return human
    return restricted_mcp_grants(server, access_token)


def discovery_capabilities(
    server: FastMCP, access_token: AccessToken | McpAccessTokenAvailability,
) -> tuple[ConnectorCapabilityRef, ...] | None:
    middleware: McpCallerSnapshotMiddleware | None = getattr(server, "caller_snapshot_middleware", None)
    if middleware is not None and isinstance(access_token, AccessToken):
        binding = middleware._current_binding(access_token)
        if binding is not None:
            return None if binding.connectors is _ConnectorFallback.GROUP_ONLY else binding.discovery
    return () if restricted_mcp_grants(server, access_token) is not None else None


def current_restricted_grants(server: FastMCP) -> ConnectorGrantSnapshot | DeniedManagedGrants | None:
    return connector_mcp_grants(server, get_access_token() or McpAccessTokenAvailability.UNAVAILABLE)


def capture_mcp_caller(
    server: FastMCP, access_token: AccessToken | McpAccessTokenAvailability,
    claim_fields: Sequence[str], policy: LegacyGroupClaimPolicy,
) -> CallerSnapshot:
    if access_token is McpAccessTokenAvailability.UNAVAILABLE:
        return CallerSnapshot(
            caller=caller_context_from_access_token(None, AuthenticationProvenance.UNAVAILABLE),
            groups=GroupMembership(group_ids=()),
        )
    snapshot = verified_mcp_caller(server, access_token)
    if snapshot is not None:
        if server.permission_group_claim in claim_fields:
            return snapshot
        return CallerSnapshot(caller=snapshot.caller, groups=GroupMembership(group_ids=()))
    authentication = authentication_provenance_for_token(server.auth, access_token)
    if authentication in {
        AuthenticationProvenance.UPSTREAM_VERIFIED, AuthenticationProvenance.MANAGED_CREDENTIAL, AuthenticationProvenance.UNAVAILABLE,
    }:
        groups = GroupMembership(group_ids=())
    else:
        observed_claims = getattr(access_token, "claims", {})
        claims = observed_claims if isinstance(observed_claims, Mapping) else {}
        groups = resolve_legacy_group_membership(claims, claim_fields, policy)
    return CallerSnapshot(caller=caller_context_from_access_token(access_token, authentication), groups=groups)
