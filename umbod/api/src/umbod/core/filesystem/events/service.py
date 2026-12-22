from dataclasses import dataclass
from uuid import UUID

from umbod.core.callers import CallerSnapshot
from umbod.core.messaging.event_service import EventRow, EventStream
from umbod.core.persistence import ReadSession

from ..authorization import FilesystemIdentityResolver, PermissionDenied, ResolvedIdentity, UnresolvedIdentity
from ..authorization.service import resolved_access
from ..errors import MissingNode
from ..models import NodeKind, Permission
from ..namespaces.models import NamespacePolicy
from ..stores.access_control import SessionAccessReader
from ..stores.events import high_watermark, read_changes
from ..stores.namespace import SessionNodeReader
from .cursor import Subscription
from .models import Change, ChangeKind

__all__ = ["FilesystemEventProvider", "FilesystemEventRequest"]

_READ = frozenset({Permission.DISCOVER, Permission.READ})
_FILE_CHANGES = {ChangeKind.CONTENT_CHANGED, ChangeKind.METADATA_CHANGED}


@dataclass(frozen=True)
class FilesystemEventRequest:
    kind: ChangeKind
    node_id: UUID


@dataclass(frozen=True)
class _Access:
    identity: ResolvedIdentity
    nodes: SessionNodeReader
    grants: SessionAccessReader

    async def require_target(self, subscription: Subscription) -> NamespacePolicy:
        kind = NodeKind.FILE if subscription.kind in _FILE_CHANGES else NodeKind.DIRECTORY
        policy, permissions = await resolved_access(self.identity, subscription.node_id, self.nodes, self.grants)
        if policy is None or not _READ.issubset(permissions):
            raise PermissionDenied()
        target = await self.nodes.get_node(subscription.node_id)
        if target.kind != kind:
            raise PermissionDenied()
        return policy

    async def visible(self, change: Change, policy: NamespacePolicy) -> bool:
        if change.kind in _FILE_CHANGES:
            return True
        if change.child_id is None:
            return False
        removed = change.kind == ChangeKind.CHILD_REMOVED
        if removed and (
            change.namespace_root_id != policy.root_node_id
            or not _READ.issubset(policy.permissions(self.identity.principals))
        ):
            return False
        try:
            child = await self.nodes.get_node(change.child_id)
        except MissingNode:
            return removed
        if not removed and child.parent_id != change.node_id:
            return False
        _, permissions = await resolved_access(self.identity, child.id, self.nodes, self.grants)
        return _READ.issubset(permissions)


@dataclass(frozen=True)
class _Stream:
    session: ReadSession
    subscription: Subscription
    access: _Access
    policy: NamespacePolicy
    watermark: int

    @property
    def after_position(self) -> int:
        return 0

    def binding(self) -> bytes:
        return self.subscription.binding()

    async def read(self, *, after: int, through: int, limit: int) -> tuple[EventRow[Change], ...]:
        changes = await read_changes(
            self.session, kind=self.subscription.kind, node_id=self.subscription.node_id,
            after=after, through=through, limit=limit,
        )
        return tuple(EventRow(change.sequence, change.occurred_at, change) for change in changes)

    async def visible(self, value: Change) -> bool:
        return await self.access.visible(value, self.policy)


class FilesystemEventProvider:
    def __init__(self, resolver: FilesystemIdentityResolver) -> None:
        self._resolver = resolver

    async def open(
        self, session: ReadSession, caller: CallerSnapshot, request: FilesystemEventRequest,
    ) -> EventStream[Change]:
        identity = await self._resolver.resolve(caller)
        if isinstance(identity, UnresolvedIdentity):
            raise PermissionDenied()
        subscription = Subscription(identity.user, request.kind, request.node_id)
        access = _Access(identity, SessionNodeReader(session), SessionAccessReader(session))
        policy = await access.require_target(subscription)
        return _Stream(session, subscription, access, policy, await high_watermark(session))
