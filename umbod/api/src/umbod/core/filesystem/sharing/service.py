from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

from umbod.core.callers import CallerSnapshot
from umbod.core.identity_directory.user_models import UserSearchQuery, normalized_name

from ..authorization import (
    FilesystemIdentityResolver, PermissionDenied, ResolvedIdentity,
    UnresolvedIdentity,
)
from ..authorization.managed import (
    FilesystemCaller, FilesystemIdentity, ManagedFilesystemCaller, ManagedNamespaceIdentity, authorized_identity,
)
from ..authorization.service import managed_visible_nodes, resolved_access
from ..errors import RevisionConflict
from ..models import AccessGrant, NodeId, NodeKind, Ownership, Permission, Principal, PrincipalType, managed_principal
from ..ports import SessionAccess
from .directory import SharingUsers
from .errors import InvalidSharingPolicy, SharingPolicyUnavailable
from .models import (
    ALL_RECIPIENT_TYPES, ManagedSharingTarget, ManagedSharingRecipient, recipient_key,
    EligibleSharingGroup, EligibleSharingGroups, NodePolicyView, NodePolicyState,
    NodeSharingSummaries, NodeSharingSummary, ReplaceNodePolicy, SetDirectoryInheritance,
    RestrictedNodeSharingSummary, ShareableNodeSharingSummary, ShareNodePolicy, ShareNodeResult,
    GroupSharingTarget, GroupSharingRecipient, UserSharingRecipient, SharingRecipient,
    SharingTarget, SharingScope, SharingRecipientSearchQuery, SharingRecipientSearchResult,
)
from .ports import SharingDirectory, SharingReader, SharingSession, SharingTransactions
from .projection import (
    PolicyProjection, bind_recipients, local_managed_targets, project_grants, project_policy,
)


_SEARCH_LIMIT = 50


@dataclass(frozen=True)
class SharingTargetAccess:
    ownership: Ownership
    shared_namespace: bool


class SharingService:
    def __init__(
        self, resolver: FilesystemIdentityResolver, transactions: SharingTransactions, issuer: str,
    ) -> None:
        if not isinstance(issuer, str) or not issuer.strip():
            raise SharingPolicyUnavailable()
        self._resolver = resolver
        self._transactions = transactions
        self._issuer = issuer

    async def _identity(self, snapshot: CallerSnapshot) -> ResolvedIdentity:
        if not isinstance(snapshot, CallerSnapshot):
            raise PermissionDenied()
        identity = await self._resolver.resolve(snapshot)
        if isinstance(identity, UnresolvedIdentity):
            raise PermissionDenied()
        return identity

    @staticmethod
    async def _session_identity(session: SharingReader, identity: ResolvedIdentity) -> ResolvedIdentity:
        if isinstance(session.access_control, SessionAccess):
            return await identity.in_session(session.access_control.authorization_session)
        return identity

    async def _target(
        self, session: SharingReader, identity: FilesystemIdentity, node_id: NodeId,
    ) -> SharingTargetAccess | None:
        policy, permissions = await resolved_access(identity, node_id, session.namespace, session.access_control)
        if policy is None or policy.root_node_id == node_id or not {Permission.DISCOVER, Permission.SHARE}.issubset(permissions):
            return None
        ownership = await session.access_control.find_owner(node_id)
        if not isinstance(ownership, Ownership) or ownership.node_id != node_id:
            return None
        return SharingTargetAccess(ownership=ownership, shared_namespace=policy.kind == "shared")

    async def _observe(
        self, session: SharingReader, identity: FilesystemIdentity, node_id: NodeId,
    ) -> NodePolicyState:
        target = await self._target(session, identity, node_id)
        if target is None:
            raise PermissionDenied()
        return await self._state(session, target, await session.groups.registered_group_ids())

    async def _state(
        self, session: SharingReader, target: SharingTargetAccess, group_ids: frozenset[str],
    ) -> NodePolicyState:
        node_id = target.ownership.node_id
        node = await session.namespace.get_node(node_id)
        return NodePolicyState(
            node=node, ownership=target.ownership,
            inheritance=await session.access_control.get_inheritance(node_id),
            supports_inheritance=target.shared_namespace and node.kind == NodeKind.DIRECTORY,
            grants=tuple(await session.access_control.list_grants(node_id)),
            registered_group_ids=group_ids,
        )

    def _require_binding(self, snapshot: ManagedFilesystemCaller) -> None:
        if snapshot.issuer != self._issuer or snapshot.registry is not self._transactions.registry:
            raise PermissionDenied()

    @asynccontextmanager
    async def _sharing[Session: SharingReader](
        self, snapshot: FilesystemCaller, node_id: NodeId, scope: AbstractAsyncContextManager[Session],
    ) -> AsyncIterator[tuple[Session, NodePolicyState, SharingUsers]]:
        if isinstance(snapshot, ManagedFilesystemCaller):
            self._require_binding(snapshot)
        async with scope as session:
            async with authorized_identity(self._resolver, snapshot, session.access_control) as identity:
                if identity.actor.issuer != self._issuer:
                    raise PermissionDenied()
                state = await self._observe(session, identity, node_id)
                authority = identity if isinstance(identity, ManagedNamespaceIdentity) else snapshot
                if isinstance(authority, ManagedFilesystemCaller):
                    raise PermissionDenied()
                yield session, state, SharingUsers(session.users, self._issuer, authority)

    async def summarize_nodes(
        self, snapshot: FilesystemCaller, node_ids: tuple[NodeId, ...],
    ) -> NodeSharingSummaries:
        unique_ids = tuple(dict.fromkeys(node_ids))
        if isinstance(snapshot, ManagedFilesystemCaller):
            self._require_binding(snapshot)
            async with self._transactions.read() as session:
                async with authorized_identity(self._resolver, snapshot, session.access_control) as identity:
                    if not isinstance(identity, ManagedNamespaceIdentity):
                        raise PermissionDenied()
                    visible = await managed_visible_nodes(identity, unique_ids)
                    shareable = tuple(
                        item.node.id for item in visible
                        if identity.ordinary(item.node.id) and Permission.SHARE in item.authority.permissions
                    )
                    grants = await session.owned_grants(shareable)
                    return await self._summaries(session, identity, unique_ids, grants)
        identity = await self._identity(snapshot)
        if identity.actor.issuer != self._issuer:
            raise PermissionDenied()
        if not unique_ids:
            return NodeSharingSummaries(nodes=())
        async with self._transactions.read() as session:
            identity = await self._session_identity(session, identity)
            grants = {}
            for node_id in unique_ids:
                if await self._target(session, identity, node_id) is not None:
                    grants[node_id] = tuple(await session.access_control.list_grants(node_id))
            return await self._summaries(session, snapshot, unique_ids, grants)

    async def _summaries(
        self, session: SharingDirectory, authority: CallerSnapshot | ManagedNamespaceIdentity,
        node_ids: tuple[NodeId, ...], grants: dict[NodeId, tuple[AccessGrant, ...]],
    ) -> NodeSharingSummaries:
        combined = tuple(grant for entries in grants.values() for grant in entries if grant.supported)
        recipients = await self._recipients(session, authority, combined, False) if grants else {}
        summaries: list[NodeSharingSummary] = []
        for node_id in node_ids:
            if node_id not in grants:
                summaries.append(RestrictedNodeSharingSummary(node_id=node_id, can_share=False))
            else:
                summaries.append(ShareableNodeSharingSummary(
                    node_id=node_id, can_share=True, grants=project_grants(grants[node_id], recipients),
                ))
        return NodeSharingSummaries(nodes=tuple(summaries))

    async def _recipients(
        self, session: SharingDirectory, authority: CallerSnapshot | ManagedNamespaceIdentity,
        grants: tuple[AccessGrant, ...], require_user_authority: bool,
    ) -> Mapping[Principal, SharingRecipient]:
        subjects = frozenset(
            grant.principal.id for grant in grants
            if grant.principal.type == PrincipalType.USER
            and grant.principal.issuer == self._issuer and grant.principal.id.strip()
        )
        profiles = await SharingUsers(session.users, self._issuer, authority).labels(subjects, require_user_authority)
        groups = await session.groups.registered_groups()
        targets = local_managed_targets(grants, self._issuer)
        managed = await session.managed.lookup(targets) if targets else ()
        return bind_recipients(self._issuer, groups, profiles, managed)

    async def _projection(
        self, session: SharingDirectory, snapshot: CallerSnapshot,
        state: NodePolicyState, require_user_authority: bool,
    ) -> PolicyProjection:
        recipients = await self._recipients(session, snapshot, state.grants, require_user_authority)
        return project_policy(state, self._issuer, recipients, session.managed.kinds)

    async def _eligible_groups(
        self, session: SharingDirectory, state: NodePolicyState,
    ) -> EligibleSharingGroups:
        groups = await session.groups.registered_groups()
        blocked = {
            grant.principal.id for grant in state.grants
            if grant.principal.type == PrincipalType.GROUP and grant.principal.issuer == self._issuer
            and not grant.supported
        }
        return EligibleSharingGroups(groups=tuple(
            EligibleSharingGroup(
                group_id=group.group_id, label=group.label, description=group.description,
            )
            for group in sorted(groups, key=lambda group: group.group_id)
            if group.group_id.strip() and group.group_id not in blocked
        ))

    async def search_recipients(
        self, snapshot: FilesystemCaller, node_id: NodeId, query: SharingRecipientSearchQuery,
    ) -> SharingRecipientSearchResult:
        async with self._sharing(snapshot, node_id, self._transactions.read()) as (session, state, directory):
            recipients: list[SharingRecipient] = []
            has_more = False
            if "user" in query.scope.recipient_types:
                excluded_subjects = frozenset(
                    grant.principal.id for grant in state.grants
                    if grant.principal.type == PrincipalType.USER
                    and grant.principal.issuer == self._issuer and grant.principal.id.strip()
                    and not grant.supported
                )
                users = await directory.search(UserSearchQuery(
                    query=query.query, limit=_SEARCH_LIMIT, excluded_subjects=excluded_subjects,
                ))
                recipients.extend(
                    UserSharingRecipient(type="user", user_id=user.user_id, label=user.name)
                    for user in users.users
                )
                has_more = users.has_more
            if "group" in query.scope.recipient_types:
                groups = await self._eligible_groups(session, state)
                text = normalized_name(query.query)
                recipients.extend(
                    GroupSharingRecipient(type="group", group_id=group.group_id, label=group.label)
                    for group in groups.groups
                    if text in normalized_name(group.group_id) or text in normalized_name(group.label)
                )
            if "managed" in query.scope.recipient_types:
                protected = {
                    grant.principal for grant in state.grants
                    if grant.principal.type == PrincipalType.MANAGED and grant.principal.issuer == self._issuer
                    and not grant.supported
                }
                entries = await session.managed.search(query.query, _SEARCH_LIMIT + len(protected) + 1)
                recipients.extend(
                    ManagedSharingRecipient(type="managed", target=entry.target, label=entry.label)
                    for entry in entries if managed_principal(entry.target, self._issuer) not in protected
                )
            recipients.sort(key=self._recipient_order)
            return SharingRecipientSearchResult(
                recipients=tuple(recipients[:_SEARCH_LIMIT]), has_more=has_more or len(recipients) > _SEARCH_LIMIT,
            )

    @staticmethod
    def _recipient_order(recipient: SharingRecipient) -> tuple[str, str, str, str]:
        category, kind, identifier = recipient_key(recipient)
        return category, normalized_name(recipient.label), kind, identifier

    async def inspect(
        self, snapshot: CallerSnapshot, node_id: NodeId, scope: SharingScope,
    ) -> NodePolicyView:
        identity = await self._identity(snapshot)
        async with self._transactions.read() as session:
            identity = await self._session_identity(session, identity)
            state = await self._observe(session, identity, node_id)
            projection = await self._projection(session, snapshot, state, False)
            return projection.view(state, scope, identity.user)

    async def set_inheritance(
        self, snapshot: CallerSnapshot, node_id: NodeId, command: SetDirectoryInheritance,
    ) -> NodePolicyView:
        identity = await self._identity(snapshot)
        async with self._transactions.transaction() as session:
            identity = await self._session_identity(session, identity)
            target = await self._target(session, identity, node_id)
            if target is None or target.ownership.owner != identity.user:
                raise PermissionDenied()
            state = await self._state(session, target, await session.groups.registered_group_ids())
            if not state.supports_inheritance:
                raise PermissionDenied()
            projection = await self._projection(session, snapshot, state, False)
            if command.expected_revision != projection.revision:
                raise RevisionConflict()
            if state.inheritance != command.inheritance:
                await session.access_control.set_inheritance(node_id, command.inheritance)
                state = state.model_copy(update={"inheritance": command.inheritance})
                projection = await self._projection(session, snapshot, state, False)
            return projection.view(
                state, SharingScope(recipient_types=ALL_RECIPIENT_TYPES), identity.user,
            )

    def _group_principal(
        self, state: NodePolicyState, target: GroupSharingTarget,
    ) -> Principal:
        principal = Principal(type=PrincipalType.GROUP, issuer=self._issuer, id=target.group_id)
        if target.group_id not in state.registered_group_ids:
            raise InvalidSharingPolicy()
        return principal

    async def _principal(
        self, session: SharingSession, users: SharingUsers,
        state: NodePolicyState, target: SharingTarget,
    ) -> Principal:
        if isinstance(target, GroupSharingTarget):
            return self._group_principal(state, target)
        if isinstance(target, ManagedSharingTarget):
            await session.managed.require(target.target)
            return managed_principal(target.target, self._issuer)
        return await users.principal(target.user_id)

    async def share(
        self, snapshot: FilesystemCaller, node_id: NodeId, command: ShareNodePolicy,
    ) -> ShareNodeResult:
        async with self._sharing(snapshot, node_id, self._transactions.transaction()) as (session, state, users):
            principal = await self._principal(session, users, state, command.recipient)
            grants = tuple(grant for grant in state.grants if grant.principal == principal)
            if any(not grant.supported for grant in grants):
                raise InvalidSharingPolicy()
            current = frozenset(permission for grant in grants for permission in grant.permissions)
            permissions = current | command.permissions
            recursive = state.node.kind == NodeKind.DIRECTORY and (
                any(grant.recursive for grant in grants)
                or (command.recursive if "recursive" in command.model_fields_set or not grants else False)
            )
            changed = permissions != current or recursive != any(grant.recursive for grant in grants)
            if changed:
                await session.grants.upsert(AccessGrant(
                    node_id=node_id, principal=principal,
                    permissions=set(permissions), recursive=recursive,
                ))
            return ShareNodeResult(
                node_id=node_id, recipient=command.recipient,
                permissions=permissions, recursive=recursive, changed=changed,
            )

    async def replace(
        self, snapshot: CallerSnapshot, node_id: NodeId, command: ReplaceNodePolicy,
    ) -> NodePolicyView:
        identity = await self._identity(snapshot)
        async with self._transactions.transaction() as session:
            identity = await self._session_identity(session, identity)
            state = await self._observe(session, identity, node_id)
            projection = await self._projection(
                session, snapshot, state, command.recipient_type == "user",
            )
            if command.expected_revision != projection.revision:
                raise RevisionConflict()
            users = SharingUsers(session.users, self._issuer, snapshot)
            resolved: list[AccessGrant] = []
            for requested in command.grants:
                principal = await self._principal(session, users, state, requested.recipient)
                if any(
                    grant.principal == principal and principal not in projection.editable_principals
                    for grant in state.grants
                ):
                    raise InvalidSharingPolicy()
                resolved.append(AccessGrant(
                    node_id=node_id, principal=principal,
                    permissions=set(requested.permissions),
                    recursive=state.node.kind == NodeKind.DIRECTORY and (
                        requested.recursive if "recursive" in requested.model_fields_set else next(
                            (grant.recursive for grant in state.grants if grant.principal == principal), True,
                        )
                    ),
                ))
            existing = {
                grant.principal: grant for grant in state.grants
                if grant.principal in projection.editable_principals and grant.principal.type.value == command.recipient_type
            }
            for principal in existing.keys() - {grant.principal for grant in resolved}:
                await session.access_control.remove_grant(node_id, principal)
            for grant in resolved:
                if existing.get(grant.principal) != grant:
                    await session.grants.upsert(grant)
            updated = state.model_copy(update={"grants": tuple(await session.access_control.list_grants(node_id))})
            authoritative = await self._projection(
                session, snapshot, updated, command.recipient_type == "user",
            )
            return authoritative.view(
                updated, SharingScope(recipient_types=frozenset({command.recipient_type})), identity.user,
            )
