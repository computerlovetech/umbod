from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from umbod.core.callers import CallerSnapshot
from umbod.core.group_grants.authorization import (
    GrantAuthorizationContext,
    InvalidManagedCredential,
    authorize_in_session,
    ensure_unexpired,
)
from umbod.core.group_grants.registry import (
    GrantTargetNotFound,
    GrantTargetRegistry,
    ManagedCredential,
    StaleGrantSources,
)
from umbod.core.persistence import PersistenceDecodingError, ReadSession
from umbod.core.system_settings.store import read_settings_in_session

from ..errors import MissingNode, PolicyDecodingFailure, PolicyUnavailable
from ..models import NodeId, Permission, Principal, PrincipalType, managed_principal
from ..namespace import ROOT_ID
from ..namespaces.models import NamespacePolicy, NamespaceSummary, namespace_permissions_for_access
from ..ports import AccessControlReader, SessionAccess
from .errors import PermissionDenied
from .models import ResolvedIdentity, UnresolvedIdentity
from .ports import FilesystemIdentityResolver

if TYPE_CHECKING:
    from ..stores.homes import PersonalHome


@dataclass(frozen=True, slots=True)
class ManagedFilesystemCaller:
    credential: ManagedCredential
    registry: GrantTargetRegistry
    issuer: str


@dataclass(slots=True)
class _ManagedScope:
    session: ReadSession
    context: GrantAuthorizationContext
    actor: Principal
    principals: frozenset[Principal]
    by_root: dict[NodeId, NamespacePolicy]
    visible: dict[NodeId, NamespaceSummary]
    active: bool


@dataclass(frozen=True, slots=True)
class ManagedNamespaceIdentity:
    reader: SessionAccess = field(repr=False)
    _scope: _ManagedScope = field(repr=False)

    @property
    def actor(self) -> Principal:
        self.require_active()
        return self._scope.actor

    @property
    def credential(self) -> ManagedCredential:
        return self._scope.context.credential

    @property
    def issuer(self) -> str:
        return self._scope.actor.issuer

    @property
    def policies(self) -> tuple[NamespacePolicy, ...]:
        return tuple(self._scope.by_root.values())

    def ordinary(self, node_id: NodeId) -> bool:
        return node_id != ROOT_ID and node_id not in self._scope.by_root

    def lineage_policies(self, node_ids: Iterable[NodeId]) -> tuple[NamespacePolicy, ...]:
        policies = self._scope.by_root
        return tuple(policies[node_id] for node_id in node_ids if node_id in policies)

    @property
    def principals(self) -> frozenset[Principal]:
        return self._scope.principals

    @property
    def active(self) -> bool:
        return self._scope.active

    def require_active(self) -> None:
        if not self.active or self.reader.authorization_session is not self._scope.session:
            raise PermissionDenied()
        try:
            ensure_unexpired(self._scope.context)
        except InvalidManagedCredential:
            raise PermissionDenied() from None


type FilesystemCaller = CallerSnapshot | ManagedFilesystemCaller
type FilesystemIdentity = ResolvedIdentity | ManagedNamespaceIdentity


def namespace_permissions(identity: FilesystemIdentity, policy: NamespacePolicy) -> frozenset[Permission]:
    if isinstance(identity, ResolvedIdentity):
        return identity.namespace_permissions(policy)
    if not identity.active or identity._scope.by_root.get(policy.root_node_id) != policy:
        return frozenset()
    if policy.kind == "personal":
        return policy.permissions(frozenset({identity.actor}))
    row = identity._scope.visible.get(policy.root_node_id)
    if row is None or policy.issuer != identity.issuer or row.id != policy.id:
        return frozenset()
    return row.permissions


def _item_principals(context: GrantAuthorizationContext, actor: Principal) -> frozenset[Principal]:
    groups = (Principal(type=PrincipalType.GROUP, issuer=actor.issuer, id=g.group_id) for g in context.sources.groups)
    return frozenset({actor, *groups})


async def _load_scope(session: ReadSession, caller: ManagedFilesystemCaller) -> _ManagedScope:
    from ..activation import filesystem_activation
    from ..target_grants import namespace_access_in_session

    registry = caller.registry
    context = await authorize_in_session(session, caller.credential, registry=registry)
    enabled, node_shares_enabled = await filesystem_activation(session, context.sources.target, registry=registry)
    if not enabled or not (await read_settings_in_session(session)).mcp_filesystem_enabled:
        raise PermissionDenied()
    actor = managed_principal(context.sources.target, caller.issuer)
    principals = _item_principals(context, actor) if node_shares_enabled else frozenset()
    policies, rows = await namespace_access_in_session(session, context.sources, caller.issuer, registry=registry)
    visible = {
        row.root_node_id: NamespaceSummary(
            id=row.namespace_id, root_node_id=row.root_node_id, kind="shared",
            name=row.name, description=row.description, permissions=namespace_permissions_for_access(row.effective),
        )
        for row in rows if row.effective != "none"
    }
    by_root = {policy.root_node_id: policy for policy in policies}
    if sum(actor in policy.owners for policy in policies) > 1:
        raise PermissionDenied()
    ensure_unexpired(context)
    return _ManagedScope(session, context, actor, principals, by_root, visible, True)


@asynccontextmanager
async def _authorized_namespaces(
    session: ReadSession, caller: ManagedFilesystemCaller,
) -> AsyncIterator[_ManagedScope]:
    if (
        not isinstance(caller, ManagedFilesystemCaller)
        or not isinstance(caller.registry, GrantTargetRegistry)
        or not isinstance(caller.issuer, str)
        or not caller.issuer.strip()
    ):
        raise PermissionDenied()
    try:
        scope = await _load_scope(session, caller)
    except (
        InvalidManagedCredential, GrantTargetNotFound, StaleGrantSources,
        PolicyUnavailable, PersistenceDecodingError, ValueError,
    ):
        raise PermissionDenied() from None
    try:
        yield scope
        ensure_unexpired(scope.context)
    except InvalidManagedCredential:
        raise PermissionDenied() from None
    finally:
        scope.active = False
        scope.visible.clear()
        scope.by_root.clear()
        scope.principals = frozenset()


async def list_managed_namespaces(
    identity: ManagedNamespaceIdentity, home: "PersonalHome",
) -> list[NamespaceSummary]:
    from ..stores.access_control import SessionAccessReader

    actor = identity.actor
    policy, root = home.policy, home.node
    if policy.kind != "personal" or policy.root_node_id != root.id or actor not in policy.owners:
        raise PermissionDenied()
    scope = identity._scope
    try:
        roots = await SessionAccessReader(scope.session).inheriting_roots(tuple(scope.visible))
    except (MissingNode, PolicyDecodingFailure, PersistenceDecodingError):
        raise PermissionDenied() from None
    personal = NamespaceSummary(
        id=policy.id, root_node_id=root.id, kind="personal", name=policy.name,
        description=root.metadata.attributes.get("description", ""),
        permissions=policy.permissions(frozenset({actor})),
    )
    return [personal, *(row for row in scope.visible.values() if row.root_node_id in roots)]


@asynccontextmanager
async def authorized_identity(
    resolver: FilesystemIdentityResolver, caller: FilesystemCaller, access_control: AccessControlReader,
) -> AsyncIterator[FilesystemIdentity]:
    if isinstance(caller, CallerSnapshot):
        identity = await resolver.resolve(caller)
        if isinstance(identity, UnresolvedIdentity):
            raise PermissionDenied("Unresolved filesystem identity")
        if isinstance(access_control, SessionAccess):
            identity = await identity.in_session(access_control.authorization_session)
        yield identity
        return
    if not isinstance(caller, ManagedFilesystemCaller) or not isinstance(access_control, SessionAccess):
        raise PermissionDenied()
    async with _authorized_namespaces(access_control.authorization_session, caller) as scope:
        yield ManagedNamespaceIdentity(access_control, scope)
