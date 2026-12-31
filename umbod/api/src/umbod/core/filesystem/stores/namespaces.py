from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from typing import TYPE_CHECKING, Literal, Self, cast
from uuid import UUID, uuid4

from pydantic import ConfigDict, model_validator

from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.proxies import Model
from umbod.core.group_grants.schema import GRANT_RESOURCE_KEY, GRANT_RESOURCE_KIND, GRANT_TABLE
from umbod.core.group_grants.store import DatabaseGrantStore, GrantResourceTooLong, canonical_resource_key
from umbod.core.groups.models import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import AllFields, AllOf, Database, DatabaseSession, DeleteQuery, Equals, Field, KeyCodec, NoFilter, PersistenceDecodingError, PersistenceOperationError, PydanticJsonCodec, Query, ReadSession, RowCodec, Table, TableIdentity, TextCodec, TransactionMode, Unordered, UpsertCommand

from ..errors import PolicyConflict, PolicyRevisionConflict, PolicyUnavailable, StorageFailure
from ..errors import MissingNode, NameCollision
from ..models import Node, NodeId, NodeKind, NodeMetadata, NodeUpdate, Ownership, Permission, Principal, PrincipalType, RootParent, SYSTEM_ROOT_OWNER, UnspecifiedContentType
from ..namespace import ROOT_ID, updated_details
from ..namespaces.models import (
    CreateNamespaceMetadata,
    CreateSharedNamespace,
    NamespaceDeletionRejection,
    PreparedNamespaceDeletion,
    NamespaceDetails,
    NamespaceGrant,
    NamespaceAccessChange,
    NamespaceGroupAccessChange,
    NamespaceGroupAccessFailure,
    NamespaceGroupAccessResult,
    NamespacePolicy,
    NamespaceSummary,
    SharedNamespaceGrant,
    SharedNamespaceResource,
    NamespaceWriteResult,
    SaveSharedNamespace,
    SaveNamespaceDescription,
    SaveNamespaceMetadata,
    UnknownNamespaceGroup,
    namespace_group_grant,
    retired_home_owner,
)
from ..namespaces.service import shared_view
from .access_control import SessionAccessControl, SessionAccessReader
from .discovery_events import append_discovery_changed
from .homes import HOME_TABLE, DatabaseHomeTransactions, adopt_personal, verified_home_root
from .namespace import SessionNamespace, node_record, read_nodes
from .schema import NODE_ID, NODE_KEY_PROJECTION, NODE_PARENT, NODE_TABLE, NodeKey
from .session import storage_session
from .uploads import SessionUploads


if TYPE_CHECKING:
    from ..authorization.managed import FilesystemCaller
    from ..authorization.ports import FilesystemIdentityResolver


class NamespaceKey(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")
    namespace_id: str


class NamespaceRecord(NamespaceKey):
    root_node_id: str
    payload: NamespacePolicy

    @model_validator(mode="after")
    def validate_indexes(self) -> Self:
        if self.namespace_id != str(self.payload.id) or self.root_node_id != str(self.payload.root_node_id):
            raise ValueError("Namespace index mismatch")
        return self


NAMESPACE_IDENTITY = TableIdentity("filesystem_namespaces")
NAMESPACE_ID = Field[NamespaceRecord, str](NAMESPACE_IDENTITY, "namespace_id", TextCodec())
NAMESPACE_ROOT = Field[NamespaceRecord, str](NAMESPACE_IDENTITY, "root_node_id", TextCodec())
NAMESPACE_PAYLOAD = Field[NamespaceRecord, NamespacePolicy](NAMESPACE_IDENTITY, "payload", PydanticJsonCodec(NamespacePolicy))
NAMESPACE_TABLE = Table(
    NAMESPACE_IDENTITY,
    RowCodec(NamespaceRecord, cast(tuple[Field[NamespaceRecord, object], ...], (NAMESPACE_ID, NAMESPACE_ROOT, NAMESPACE_PAYLOAD))),
    KeyCodec(NamespaceKey, cast(tuple[Field[NamespaceRecord, object], ...], (NAMESPACE_ID,))),
)


async def namespace_policies(session: ReadSession) -> list[NamespacePolicy]:
    records = await session.find_many(NAMESPACE_TABLE, Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered()))
    policies = [record.payload for record in records]
    roots = {policy.root_node_id for policy in policies}
    if len(roots) != len(policies):
        raise PersistenceDecodingError(
            NAMESPACE_TABLE.name, NAMESPACE_ROOT.name, ValueError("Duplicate namespace roots")
        )
    return policies


async def persist_policy(session: DatabaseSession, policy: NamespacePolicy) -> None:
    key = NamespaceKey(namespace_id=str(policy.id))
    await session.upsert(NAMESPACE_TABLE, UpsertCommand(key=key, row=NamespaceRecord(**key.model_dump(), root_node_id=str(policy.root_node_id), payload=policy)))
    await append_discovery_changed(session)


async def retire_managed_homes(session: DatabaseSession, principal_id: str) -> set[NodeId]:
    policies = await namespace_policies(session)
    retired: set[Principal] = set()
    for policy in policies:
        if policy.kind != "personal":
            continue
        actor, = policy.owners
        if actor.type != PrincipalType.MANAGED or actor.id != principal_id:
            continue
        if actor in retired:
            raise PersistenceOperationError("Duplicate managed homes")
        retired.add(actor)
        root = policy.root_node_id
        await verified_home_root(session, actor, root)
        owner = retired_home_owner(policy.issuer, root)
        await SessionAccessControl(session).set_owner(Ownership(node_id=root, owner=owner))
        await persist_policy(session, policy.model_copy(update={
            "owners": frozenset({owner}), "revision": policy.revision + 1,
        }))
    return {policy.root_node_id for policy in policies}


async def adopt_existing_homes(database: Database) -> None:
    async with storage_session(database, TransactionMode.SERIALIZED_WRITE) as session:
        homes = await session.find_many(HOME_TABLE, Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered()))
        namespace = SessionNamespace(session)
        access = SessionAccessControl(session)
        for home in homes:
            try:
                node = await namespace.get_node(home.payload.node_id)
            except MissingNode:
                continue
            owner = await access.find_owner(home.payload.node_id)
            if isinstance(owner, Ownership) and node.id != ROOT_ID and node.kind == NodeKind.DIRECTORY and owner.owner == home.payload.user:
                await adopt_personal(session, home.payload)


@dataclass(frozen=True, slots=True)
class _SharedNamespaceMissing:
    pass


def _find_shared_policy(
    policies: list[NamespacePolicy], namespace_id: UUID, issuer: str, expected_revision: int,
) -> NamespacePolicy | _SharedNamespaceMissing:
    for policy in policies:
        if policy.id == namespace_id and policy.kind == "shared":
            if policy.issuer != issuer:
                raise PolicyUnavailable()
            if policy.revision != expected_revision:
                raise PolicyRevisionConflict()
            return policy
    return _SharedNamespaceMissing()


async def _directories(session: ReadSession, ids: set[NodeId]) -> dict[NodeId, Node]:
    try:
        nodes = await read_nodes(session, ids)
    except MissingNode:
        raise PolicyUnavailable() from None
    if any(node.kind != NodeKind.DIRECTORY for node in nodes.values()):
        raise PolicyUnavailable()
    return nodes


async def _verified_roots(
    session: ReadSession, shared: list[NamespacePolicy], policies: list[NamespacePolicy],
) -> dict[NodeId, Node]:
    if not shared:
        return {}
    roots = await _directories(session, {policy.root_node_id for policy in shared} | {ROOT_ID})
    structural_root = roots[ROOT_ID]
    if not isinstance(structural_root.parent_id, RootParent) or structural_root.name != "":
        raise PolicyUnavailable()
    containers: set[NodeId] = set()
    for policy in shared:
        node = roots[policy.root_node_id]
        if node.name != policy.name or isinstance(node.parent_id, RootParent):
            raise PolicyUnavailable()
        if node.parent_id != ROOT_ID:
            containers.add(node.parent_id)
    if any(entry.root_node_id in containers for entry in policies):
        raise PolicyUnavailable()
    parents = await _directories(session, containers)
    if any(parent.parent_id != ROOT_ID for parent in parents.values()):
        raise PolicyUnavailable()
    return roots


async def verified_shared_root(session: ReadSession, policy: NamespacePolicy, policies: list[NamespacePolicy]) -> Node:
    try:
        return (await _verified_roots(session, [policy], policies))[policy.root_node_id]
    except PersistenceDecodingError:
        raise PolicyUnavailable() from None


async def shared_namespace_details(
    session: ReadSession, issuer: str,
) -> tuple[tuple[NamespacePolicy, ...], tuple[NamespaceDetails, ...]]:
    if not issuer.strip():
        raise PolicyUnavailable()
    policies = await namespace_policies(session)
    shared = [policy for policy in policies if policy.kind == "shared" and policy.issuer == issuer]
    roots = await _verified_roots(session, shared, policies)
    shared.sort(key=lambda policy: (policy.name, str(policy.id)))
    return tuple(policies), tuple(_details(policy, roots[policy.root_node_id]) for policy in shared)


def _updated_namespace_metadata(
    node: Node, command: SaveNamespaceMetadata,
) -> NodeMetadata:
    if not isinstance(command, SaveNamespaceDescription):
        return node.metadata
    attributes = dict(node.metadata.attributes)
    attributes.pop("description", None)
    if command.description:
        attributes["description"] = command.description
    return NodeMetadata(content_type=node.metadata.content_type, attributes=attributes)


async def _current_groups(session: ReadSession, changes: list[NamespaceAccessChange]) -> bool:
    for change in changes:
        current = await read_group_instance(session, change.group_id)
        if current is None or current.instance_id != change.instance_id:
            return False
    return True


def _updated_grants(
    policy: NamespacePolicy, changes: list[NamespaceAccessChange],
) -> tuple[NamespaceGrant, ...]:
    if not changes:
        return policy.grants
    grants = {grant.principal.id: grant for grant in policy.grants}
    for change in changes:
        if change.access == "none":
            grants.pop(change.group_id, None)
        else:
            principal = Principal(type=PrincipalType.GROUP, issuer=policy.issuer, id=change.group_id)
            grants[change.group_id] = namespace_group_grant(policy.root_node_id, principal, change.access)
    return tuple(grants.values())


class DatabaseNamespaceGroupAccessPatcher:
    def __init__(self, database: Database, issuer: str) -> None:
        self._database = database
        self._issuer = issuer

    async def patch_group_access(
        self, group: GroupInstance, command: NamespaceGroupAccessChange,
    ) -> NamespaceGroupAccessResult:
        try:
            async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
                changes = [NamespaceAccessChange(group_id=group.group_id, instance_id=group.instance_id, access=command.access)]
                if not await _current_groups(session, changes):
                    return NamespaceGroupAccessFailure.GROUP_INSTANCE_CHANGED
                return await self._patch_policy(session, changes, command)
        except PolicyRevisionConflict:
            return NamespaceGroupAccessFailure.FILESYSTEM_POLICY_STALE
        except PolicyUnavailable:
            return NamespaceGroupAccessFailure.FILESYSTEM_POLICY_UNAVAILABLE
        except StorageFailure:
            return NamespaceGroupAccessFailure.STORAGE_UNAVAILABLE

    async def _patch_policy(
        self, session: DatabaseSession, changes: list[NamespaceAccessChange], command: NamespaceGroupAccessChange,
    ) -> NamespaceGroupAccessResult:
        if not self._issuer.strip():
            return NamespaceGroupAccessFailure.FILESYSTEM_POLICY_UNAVAILABLE
        try:
            policies = await namespace_policies(session)
        except PersistenceDecodingError:
            raise PolicyUnavailable() from None
        policy = _find_shared_policy(policies, command.namespace_id, self._issuer, command.expected_revision)
        if isinstance(policy, _SharedNamespaceMissing):
            return NamespaceGroupAccessFailure.FILESYSTEM_POLICY_CONFLICT
        await verified_shared_root(session, policy, policies)
        grants = _updated_grants(policy, changes)
        if grants != policy.grants:
            await persist_policy(session, policy.model_copy(update={"grants": grants, "revision": policy.revision + 1}))
        return "applied"


def _details(policy: NamespacePolicy, root: Node) -> NamespaceDetails:
    return NamespaceDetails(
        policy=policy, description=root.metadata.attributes.get("description", ""), root_revision=root.revision,
    )


class DatabaseNamespaceRegistry:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def list_visible(
        self, caller: "FilesystemCaller", resolver: "FilesystemIdentityResolver",
    ) -> list[NamespaceSummary]:
        from ..authorization.managed import ManagedNamespaceIdentity, list_managed_namespaces

        homes = DatabaseHomeTransactions(self._database)
        async with homes.authorized_home(caller, resolver) as (identity, home, session):
            if isinstance(identity, ManagedNamespaceIdentity):
                return await list_managed_namespaces(identity, home)
            _, shared = await shared_namespace_details(session, identity.user.issuer)
            roots = await SessionAccessReader(session).inheriting_roots(tuple(item.policy.root_node_id for item in shared))
            visible: list[NamespaceSummary] = []
            for entry in (_details(home.policy, home.node), *shared):
                policy = entry.policy
                if policy.kind == "shared" and policy.root_node_id not in roots:
                    continue
                permissions = identity.namespace_permissions(policy)
                if Permission.DISCOVER in permissions:
                    visible.append(NamespaceSummary(
                        id=policy.id, root_node_id=policy.root_node_id, name=policy.name, kind=policy.kind,
                        description=entry.description, permissions=permissions,
                    ))
            return visible

    async def list(self) -> list[NamespaceDetails]:
        async with self._database.read_session() as session:
            policies = await namespace_policies(session)
            namespace = SessionNamespace(session)
            details: list[NamespaceDetails] = []
            for policy in policies:
                root = await namespace.get_node(policy.root_node_id)
                details.append(_details(policy, root))
            return details

    async def provision_personal(self, user: Principal) -> NamespacePolicy:
        return await DatabaseHomeTransactions(self._database).provision_personal(user)

    async def _create_container(self, session: DatabaseSession) -> NodeId:
        try:
            container = await SessionNamespace.provisioning(session).create_node(ROOT_ID, str(uuid4()), NodeKind.DIRECTORY, NodeMetadata(content_type=UnspecifiedContentType(), attributes={}))
        except NameCollision:
            raise PolicyConflict() from None
        await SessionAccessControl(session).set_owner(Ownership(node_id=container.id, owner=SYSTEM_ROOT_OWNER))
        return container.id

    async def create(self, command: CreateNamespaceMetadata, issuer: str) -> NamespaceWriteResult:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            policies = await namespace_policies(session)
            if any(policy.kind == "shared" and policy.name == command.name for policy in policies):
                raise PolicyConflict()
            changes = command.access_changes.copy() if isinstance(command, CreateSharedNamespace) else []
            if not await _current_groups(session, changes):
                return UnknownNamespaceGroup()
            namespace = SessionNamespace.provisioning(session)
            await namespace.initialize_root()
            container_id = await self._create_container(session)
            node = await namespace.create_node(container_id, command.name, NodeKind.DIRECTORY, NodeMetadata(content_type=UnspecifiedContentType(), attributes={"description": command.description} if command.description else {}))
            await SessionAccessControl(session).set_owner(Ownership(node_id=node.id, owner=SYSTEM_ROOT_OWNER))
            policy = NamespacePolicy(
                id=uuid4(), root_node_id=node.id, name=command.name, kind="shared", issuer=issuer,
                revision=1, owners=frozenset(), grants=(),
            )
            policy = policy.model_copy(update={"grants": _updated_grants(policy, changes)})
            await persist_policy(session, policy)
            return shared_view(_details(policy, node))

    async def save(self, namespace_id: UUID, command: SaveNamespaceMetadata, issuer: str) -> NamespaceWriteResult:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            policies = await namespace_policies(session)
            policy = _find_shared_policy(policies, namespace_id, issuer, command.expected_revision)
            if isinstance(policy, _SharedNamespaceMissing):
                raise PolicyConflict()
            if any(other.kind == "shared" and other.id != namespace_id and other.name == command.name for other in policies):
                raise PolicyConflict()
            changes = command.access_changes.copy() if isinstance(command, SaveSharedNamespace) else []
            if not await _current_groups(session, changes):
                return UnknownNamespaceGroup()
            grants = _updated_grants(policy, changes)
            node = await verified_shared_root(session, policy, policies)
            if isinstance(command, SaveNamespaceDescription) and node.revision != command.expected_root_revision:
                raise PolicyRevisionConflict()
            parent_id = node.parent_id
            if node.name != command.name:
                if parent_id == ROOT_ID:
                    parent_id = await self._create_container(session)
                elif not isinstance(parent_id, UUID):
                    raise PolicyConflict()
                siblings = await SessionNamespace(session).list_children(parent_id)
                if any(sibling.id != node.id and sibling.name == command.name for sibling in siblings):
                    raise PolicyConflict()
            metadata = _updated_namespace_metadata(node, command)
            if node.name != command.name or metadata != node.metadata:
                node = updated_details(node, NodeUpdate(name=command.name, parent_id=parent_id, metadata=metadata), node.revision)
                await session.upsert(NODE_TABLE, UpsertCommand(key=NodeKey(node_id=str(node.id)), row=node_record(node)))
            elif grants == policy.grants:
                return shared_view(_details(policy, node))
            updated = policy.model_copy(update={
                "name": command.name,
                "revision": policy.revision + 1,
                "grants": grants,
            })
            await persist_policy(session, updated)
            return shared_view(_details(updated, node))


async def _reviewed_namespace(session: ReadSession, details: NamespaceDetails) -> PreparedNamespaceDeletion:
    resource = SharedNamespaceResource.from_policy(details.policy)
    predicate = AllOf((
        Equals(GRANT_RESOURCE_KIND, resource.kind),
        Equals(GRANT_RESOURCE_KEY, canonical_resource_key(resource)),
    ))
    rows = await session.find_many(GRANT_TABLE, Query(predicate, AllFields(), Unordered()))
    if not rows:
        return PreparedNamespaceDeletion(details=details)
    recipients = sorted(row.model_dump_json() for row in rows)
    digest = sha256("\n".join(recipients).encode()).hexdigest()
    return PreparedNamespaceDeletion(
        details=details, managed_grant_count=len(rows), managed_grant_digest=digest,
    )


async def prepare_delete_namespace_in_session(
    session: DatabaseSession, namespace_id: UUID, expected_revision: int, expected_root_revision: int, issuer: str,
) -> PreparedNamespaceDeletion | NamespaceDeletionRejection:
    if not issuer.strip():
        return NamespaceDeletionRejection(code="namespace_unavailable")
    try:
        policies = await namespace_policies(session)
        policy = _find_shared_policy(policies, namespace_id, issuer, expected_revision)
        if isinstance(policy, _SharedNamespaceMissing):
            return NamespaceDeletionRejection(code="namespace_not_found")
        if type(expected_revision) is not int:
            return NamespaceDeletionRejection(code="namespace_revision_conflict")
        root = await verified_shared_root(session, policy, policies)
        owner = await SessionAccessControl(session).find_owner(root.id)
    except PolicyRevisionConflict:
        return NamespaceDeletionRejection(code="namespace_revision_conflict")
    except (PolicyUnavailable, PersistenceDecodingError):
        return NamespaceDeletionRejection(code="namespace_unavailable")
    if not isinstance(owner, Ownership) or owner.owner != SYSTEM_ROOT_OWNER:
        return NamespaceDeletionRejection(code="namespace_unavailable")
    if type(expected_root_revision) is not int or root.revision != expected_root_revision:
        return NamespaceDeletionRejection(code="namespace_root_revision_conflict")
    child = await session.find_one(
        NODE_TABLE, Query(Equals(NODE_PARENT, str(root.id)), NODE_KEY_PROJECTION, Unordered()),
    )
    if child is not None:
        return NamespaceDeletionRejection(code="namespace_not_empty")
    if await SessionUploads(session).has_active_destination(root.id, datetime.now(timezone.utc)):
        return NamespaceDeletionRejection(code="namespace_active_uploads")
    try:
        return await _reviewed_namespace(session, _details(policy, root))
    except (GrantResourceTooLong, PersistenceDecodingError):
        return NamespaceDeletionRejection(code="namespace_unavailable")


async def recheck_namespace_deletion_in_session(
    session: DatabaseSession, target: PreparedNamespaceDeletion, issuer: str,
) -> PreparedNamespaceDeletion | NamespaceDeletionRejection:
    policy = target.details.policy
    if policy.issuer != issuer:
        return NamespaceDeletionRejection(code="namespace_unavailable")
    current = await prepare_delete_namespace_in_session(
        session, policy.id, policy.revision, target.details.root_revision, issuer,
    )
    if isinstance(current, NamespaceDeletionRejection):
        return current
    if current.details.policy.root_node_id != policy.root_node_id or current.details.description != target.details.description:
        return NamespaceDeletionRejection(code="namespace_root_revision_conflict")
    if current != target:
        return NamespaceDeletionRejection(code="namespace_revision_conflict")
    return current


async def delete_prepared_namespace_in_session(
    session: DatabaseSession, target: PreparedNamespaceDeletion, issuer: str,
    *, registry: GrantTargetRegistry,
) -> Literal[True] | NamespaceDeletionRejection:
    current = await recheck_namespace_deletion_in_session(session, target, issuer)
    if isinstance(current, NamespaceDeletionRejection):
        return current
    policy = current.details.policy
    resource = SharedNamespaceResource.from_policy(policy)
    store = DatabaseGrantStore(session, resource.kind, SharedNamespaceGrant, registry=registry)
    if await store.revoke_resource(resource) != current.managed_grant_count:
        raise PersistenceOperationError("Failed to remove reviewed namespace grants")
    if await session.delete(NAMESPACE_TABLE, DeleteQuery(Equals(NAMESPACE_ID, str(policy.id)))) != 1:
        raise PersistenceOperationError("Failed to remove reviewed namespace policy")
    if await session.delete(NODE_TABLE, DeleteQuery(Equals(NODE_ID, str(policy.root_node_id)))) != 1:
        raise PersistenceOperationError("Failed to remove reviewed namespace root")
    await SessionAccessControl(session).clear_node(policy.root_node_id)
    return True
