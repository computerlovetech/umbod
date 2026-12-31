from dataclasses import dataclass, field, replace
from uuid import UUID

from umbod.core.callers import CallerSnapshot
from umbod.core.messaging.event_service import EventRow, EventStream
from umbod.core.persistence import PersistenceDecodingError, ReadSession

from ..authorization import FilesystemIdentityResolver, PermissionDenied, ResolvedIdentity, UnresolvedIdentity
from ..authorization.service import resolved_access
from ..errors import MissingNode
from ..models import NodeKind, Permission
from ..namespaces.models import NamespacePolicy
from ..stores.access_control import SessionAccessReader
from ..stores.events import high_watermark, read_changes
from ..stores.namespace import SessionNodeReader
from .cursor import Subscription
from .models import Change, ChangeKind, NoEvidence, RemovalEvidence
from .removal import RemovalLineage, removal_access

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

    async def readable_child(self, child_id: UUID) -> bool:
        _, permissions = await resolved_access(self.identity, child_id, self.nodes, self.grants)
        return _READ.issubset(permissions)


@dataclass(frozen=True)
class _Stream:
    session: ReadSession
    subscription: Subscription
    access: _Access
    policy: NamespacePolicy
    watermark: int
    removals: dict[int, RemovalEvidence] = field(default_factory=dict, repr=False)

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
        self.removals.clear()
        rows = []
        for change in changes:
            if isinstance(change.removal, RemovalEvidence):
                self.removals[change.sequence] = change.removal
                change = replace(change, removal=NoEvidence())
            rows.append(EventRow(change.sequence, change.occurred_at, change))
        return tuple(rows)

    async def visible(self, value: Change) -> bool:
        if value.kind in _FILE_CHANGES:
            return True
        if value.child_id is None:
            return False
        try:
            if value.kind == ChangeKind.CHILD_CREATED:
                child = await self.access.nodes.get_node(value.child_id)
                return child.parent_id == value.node_id and await self.access.readable_child(value.child_id)
            return await self._removed(value, value.child_id)
        except (MissingNode, PersistenceDecodingError):
            return False

    async def _removed(self, change: Change, child_id: UUID) -> bool:
        proof = self.removals.get(change.sequence)
        if proof is None or change.namespace_root_id != self.policy.root_node_id:
            return False
        if not proof.before.nodes or len(proof.before.namespaces) != 1:
            return False
        if any("inheritance" not in node.model_fields_set for node in proof.before.nodes):
            return False
        child = proof.before.nodes[0]
        if child.node_id != child_id or child.parent_id != change.node_id:
            return False
        identity = self.access.identity
        prior = removal_access(proof.before, identity)
        policy = prior.namespace(child_id)
        if policy is None or policy.id != self.policy.id or not _READ.issubset(prior.permissions(child_id)):
            return False
        if not proof.deleted:
            return await self.access.readable_child(child_id)
        if child.kind != NodeKind.FILE:
            return False
        current = await RemovalLineage(self.session, self.access.nodes).snapshot(child, self.policy, surviving=True)
        return _READ.issubset(removal_access(current, identity).permissions(child_id))


class FilesystemEventProvider:
    def __init__(self, resolver: FilesystemIdentityResolver) -> None:
        self._resolver = resolver

    async def open(
        self, session: ReadSession, caller: CallerSnapshot, request: FilesystemEventRequest,
    ) -> EventStream[Change]:
        identity = await self._resolver.resolve(caller)
        if isinstance(identity, UnresolvedIdentity):
            raise PermissionDenied()
        identity = await identity.in_session(session)
        subscription = Subscription(identity.user, request.kind, request.node_id)
        access = _Access(identity, SessionNodeReader(session), SessionAccessReader(session))
        policy = await access.require_target(subscription)
        return _Stream(session, subscription, access, policy, await high_watermark(session))
