from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.umbod.core.filesystem.test_namespaces import shared
from umbod.core.filesystem import Ownership, Principal, PrincipalType, SYSTEM_ROOT_OWNER
from umbod.core.filesystem.namespace import ROOT_ID
from umbod.core.filesystem.namespaces import (
    NamespaceDeletionCode, NamespaceDeletionRejection, NamespacePolicy, PreparedNamespaceDeletion,
)
from umbod.core.filesystem.namespaces.models import namespace_group_grant
from umbod.core.filesystem.stores.access_control import SessionAccessControl
from umbod.core.filesystem.stores.namespace import SessionNamespace, node_record
from umbod.core.filesystem.stores.namespaces import (
    DatabaseNamespaceRegistry, delete_prepared_namespace_in_session, persist_policy, prepare_delete_namespace_in_session,
)
from umbod.core.filesystem.stores.schema import NODE_TABLE, NodeKey
from umbod.core.persistence import DatabaseSession, PersistenceRuntime, TransactionMode, UpsertCommand


@pytest.mark.asyncio
async def test_personal_policy_cannot_be_prepared_or_loaded_as_a_deletion(filesystem_runtime: PersistenceRuntime) -> None:
    database = filesystem_runtime.database
    registry = DatabaseNamespaceRegistry(database)
    personal = await registry.provision_personal(Principal(type=PrincipalType.USER, issuer="issuer", id="alice"))
    (details,) = await registry.list()
    with pytest.raises(ValidationError):
        PreparedNamespaceDeletion(details=details)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for identifier in (personal.id, personal.root_node_id, uuid4()):
            result = await prepare_delete_namespace_in_session(session, identifier, 1, 1, "issuer")
            assert result == NamespaceDeletionRejection(code="namespace_not_found")
    assert await registry.list() == [details]


async def _change_stored_facts(session: DatabaseSession, policy: NamespacePolicy, change: str) -> None:
    namespace = SessionNamespace(session)
    root = await namespace.get_node(policy.root_node_id)
    access = SessionAccessControl(session)
    if change == "grant":
        grant = namespace_group_grant(root.id, policy.grants[0].principal, "read")
        await persist_policy(session, policy.model_copy(update={"grants": (grant,)}))
    elif change == "owner":
        user = Principal(type=PrincipalType.USER, issuer="issuer", id="alice")
        await access.set_owner(Ownership(node_id=root.id, owner=user))
    elif change == "mismatched_name":
        await persist_policy(session, policy.model_copy(update={"name": "Invalid"}))
    elif change == "replacement":
        replacement = await namespace.create_node(ROOT_ID, root.name, root.kind, root.metadata)
        await access.set_owner(Ownership(node_id=replacement.id, owner=SYSTEM_ROOT_OWNER))
        grant = policy.grants[0].model_copy(update={"node_id": replacement.id})
        await persist_policy(session, policy.model_copy(update={"root_node_id": replacement.id, "grants": (grant,)}))
    else:
        metadata = root.metadata.model_copy(update={"attributes": {"description": "Edited"}})
        edited = root.model_copy(update={"metadata": metadata})
        await session.upsert(NODE_TABLE, UpsertCommand(key=NodeKey(node_id=str(root.id)), row=node_record(edited)))


@pytest.mark.asyncio
@pytest.mark.parametrize(("change", "code"), [
    ("grant", "namespace_revision_conflict"),
    ("description", "namespace_root_revision_conflict"),
    ("replacement", "namespace_root_revision_conflict"),
    ("owner", "namespace_unavailable"),
    ("mismatched_name", "namespace_unavailable"),
])
async def test_approval_rechecks_stored_facts_even_at_identical_revisions(
    filesystem_runtime: PersistenceRuntime, change: str, code: NamespaceDeletionCode,
) -> None:
    database = filesystem_runtime.database
    view = await shared(database)
    registry = DatabaseNamespaceRegistry(database)
    (details,) = await registry.list()
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        target = await prepare_delete_namespace_in_session(session, view.id, view.revision, view.root_revision, "issuer")
        assert target == PreparedNamespaceDeletion(details=details)
        await _change_stored_facts(session, details.policy, change)

    changed = await registry.list()
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        result = await delete_prepared_namespace_in_session(session, target, "issuer")
        assert result == NamespaceDeletionRejection(code=code)
    assert await registry.list() == changed
