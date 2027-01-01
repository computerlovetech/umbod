from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast
from unittest.mock import Mock, create_autospec
from uuid import uuid4

import pytest
from pydantic import ValidationError

from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem import MissingNode, Node, NodeId, Permission, StorageFailure
from umbod.core.filesystem.authorization import FilesystemAuthorization, FilesystemIdentityResolver, PermissionDenied
from umbod.core.filesystem.ports import NamespaceReader
from umbod.core.filesystem.transactions import FilesystemTransactions
from umbod.core.filesystem.browsing import BrowsingService, FilesystemBrowsing, NodeSummary, summary
from umbod.core.filesystem.namespace import initial_root
from tests.support.filesystem.authorization import caller


@dataclass(frozen=True)
class BrowsingMocks:
    browsing: FilesystemBrowsing
    namespace: Mock
    authorization: Mock
    root: Node


@pytest.fixture
def browsing_mocks() -> BrowsingMocks:
    namespace = create_autospec(NamespaceReader, instance=True, spec_set=True)
    authorization = create_autospec(FilesystemAuthorization, instance=True, spec_set=True)
    root = initial_root()
    namespace.get_node.return_value = root
    namespace.list_children.return_value = []
    browsing: FilesystemBrowsing = BrowsingService(
        cast(NamespaceReader, namespace), cast(FilesystemAuthorization, authorization),
        create_autospec(FilesystemIdentityResolver, instance=True, spec_set=True),
        create_autospec(FilesystemTransactions, instance=True, spec_set=True),
    )
    return BrowsingMocks(browsing, namespace, authorization, root)


async def observe(context: BrowsingMocks, operation: str) -> Sequence[NodeSummary]:
    if operation == "node":
        return [await context.browsing.get_node(caller("alice"), context.root.id)]
    return await context.browsing.list_children(caller("alice"), context.root.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["node", "list"])
async def test_browsing_uses_only_discover_and_necessary_namespace_reads(
    browsing_mocks: BrowsingMocks, operation: str,
) -> None:
    context = browsing_mocks
    result = await observe(context, operation)
    assert len(result) == (0 if operation == "list" else 1)
    context.authorization.require.assert_awaited_once_with(caller("alice"), context.root.id, Permission.DISCOVER)
    context.authorization.decide.assert_not_called()
    context.namespace.get_node.assert_awaited_once_with(context.root.id)
    if operation == "list":
        context.namespace.list_children.assert_awaited_once_with(context.root.id)
    else:
        context.namespace.list_children.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["node", "list"])
async def test_denied_targets_do_not_trigger_namespace_or_ancestor_reads(
    browsing_mocks: BrowsingMocks, operation: str,
) -> None:
    context = browsing_mocks
    context.authorization.require.side_effect = PermissionDenied("sensitive identity or storage detail")
    with pytest.raises(PermissionDenied, match=f"^discover denied for node {context.root.id}$") as caught:
        await observe(context, operation)
    assert caught.value.__suppress_context__
    assert "sensitive" not in str(caught.value)
    assert context.namespace.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_read", ["get_node", "list_children"])
@pytest.mark.parametrize("failure_type", [MissingNode, StorageFailure, RuntimeError])
async def test_namespace_absence_is_uniform_denial_and_other_failures_propagate(
    browsing_mocks: BrowsingMocks, failing_read: str, failure_type: type[Exception],
) -> None:
    context = browsing_mocks
    failure = failure_type("backend detail")
    getattr(context.namespace, failing_read).side_effect = failure
    operation = {"get_node": "node", "list_children": "list"}[failing_read]
    with pytest.raises(PermissionDenied if failure_type is MissingNode else failure_type) as caught:
        await observe(context, operation)
    if failure_type is MissingNode:
        assert str(caught.value) == f"discover denied for node {context.root.id}"
        assert caught.value.__suppress_context__
    else:
        assert caught.value is failure


@pytest.mark.asyncio
async def test_node_authorization_denial_suppresses_injected_sensitive_details(
    browsing_mocks: BrowsingMocks,
) -> None:
    context = browsing_mocks
    context.authorization.require.side_effect = PermissionDenied("sensitive root policy detail")
    with pytest.raises(PermissionDenied, match=f"^discover denied for node {context.root.id}$") as caught:
        await context.browsing.get_node(caller("alice"), context.root.id)
    assert caught.value.__suppress_context__
    assert "sensitive" not in str(caught.value)
    assert context.namespace.mock_calls == []


@pytest.mark.asyncio
async def test_parent_disappearing_after_authorization_is_uniform_denial(
    browsing_mocks: BrowsingMocks,
) -> None:
    context = browsing_mocks
    context.namespace.get_node.side_effect = MissingNode("private storage detail")
    with pytest.raises(PermissionDenied, match=f"^discover denied for node {context.root.id}$"):
        await context.browsing.list_children(caller("alice"), context.root.id)
    context.namespace.list_children.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["node", "list"])
@pytest.mark.parametrize("failure_type", [StorageFailure, RuntimeError, MissingNode])
async def test_authorization_faults_are_not_mistaken_for_namespace_absence(
    browsing_mocks: BrowsingMocks, operation: str, failure_type: type[Exception],
) -> None:
    context = browsing_mocks
    failure = failure_type("resolver or storage failed")
    context.authorization.require.side_effect = failure
    with pytest.raises(failure_type) as caught:
        await observe(context, operation)
    assert caught.value is failure


def arrange_child_failure(
    context: BrowsingMocks, position: int, failure: Exception,
) -> tuple[Node, list[Node], set[NodeId]]:
    visible = [context.root.model_copy(update={"id": uuid4(), "name": name}) for name in ("A", "C")]
    target = context.root.model_copy(update={"id": uuid4(), "name": "B"})
    children = visible.copy()
    children.insert(position, target)
    context.namespace.list_children.return_value = children
    allowed_ids = {context.root.id, *(child.id for child in children)}
    checked: set[NodeId] = set()
    expected_caller = caller("alice")

    async def require(caller: CallerSnapshot, node_id: NodeId, permission: Permission) -> None:
        assert caller == expected_caller
        assert permission == Permission.DISCOVER
        assert node_id in allowed_ids
        checked.add(node_id)
        if node_id == target.id:
            raise failure

    context.authorization.require.side_effect = require
    return target, visible, checked


@pytest.mark.asyncio
@pytest.mark.parametrize("position", [0, 1, 2], ids=["first", "middle", "last"])
@pytest.mark.parametrize("failure_type", [StorageFailure, RuntimeError, MissingNode])
async def test_child_authorization_fault_aborts_without_returning_partial_results(
    browsing_mocks: BrowsingMocks, failure_type: type[Exception], position: int,
) -> None:
    context = browsing_mocks
    failure = failure_type("child authorization failed")
    target, _, checked = arrange_child_failure(context, position, failure)
    with pytest.raises(failure_type) as caught:
        await context.browsing.list_children(caller("alice"), context.root.id)
    assert caught.value is failure
    assert {context.root.id, target.id} <= checked
    context.authorization.decide.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("position", [0, 1, 2], ids=["first", "middle", "last"])
async def test_child_denial_is_omitted_without_skipping_later_children(
    browsing_mocks: BrowsingMocks, position: int,
) -> None:
    context = browsing_mocks
    hidden, visible, checked = arrange_child_failure(context, position, PermissionDenied("denied"))
    result = await context.browsing.list_children(caller("alice"), context.root.id)
    assert [item.id for item in result] == [node.id for node in visible]
    assert checked == {context.root.id, hidden.id, *(node.id for node in visible)}
    context.authorization.decide.assert_not_called()


@pytest.mark.asyncio
async def test_kind_check_happens_after_authorization(
    browsing_mocks: BrowsingMocks,
) -> None:
    context = browsing_mocks

    async def require(observation: CallerSnapshot, node_id: object, permission: Permission) -> None:
        context.namespace.get_node.assert_not_awaited()
        assert observation == caller("alice")
        assert node_id == context.root.id
        assert permission == Permission.DISCOVER

    context.authorization.require.side_effect = require
    assert list(await context.browsing.list_children(caller("alice"), context.root.id)) == []


@pytest.mark.asyncio
async def test_summaries_detach_metadata_even_when_namespace_returns_shared_objects(
    browsing_mocks: BrowsingMocks,
) -> None:
    context = browsing_mocks
    context.root.metadata.attributes["private-attribute"] = "discover-visible"
    context.namespace.list_children.return_value = [context.root, context.root]
    first = await context.browsing.get_node(caller("alice"), context.root.id)
    second = await context.browsing.get_node(caller("alice"), context.root.id)
    listed = await context.browsing.list_children(caller("alice"), context.root.id)
    first.metadata.attributes["private-attribute"] = "changed"
    listed[0].metadata.attributes.clear()
    assert second.metadata.attributes == {"private-attribute": "discover-visible"}
    assert listed[1].metadata.attributes == {"private-attribute": "discover-visible"}
    assert context.root.metadata.attributes == {"private-attribute": "discover-visible"}


@pytest.mark.parametrize("field", [
    "id", "parent_id", "name", "kind", "metadata", "created_at", "updated_at", "revision"
])
def test_summary_requires_every_explicit_field(field: str) -> None:
    payload = summary(initial_root()).model_dump(exclude={field})
    with pytest.raises(ValidationError):
        NodeSummary.model_validate(payload)


@pytest.mark.parametrize("field", ["content", "key", "size"])
def test_summary_rejects_content_or_storage_fields(field: str) -> None:
    payload = summary(initial_root()).model_dump()
    payload[field] = "forbidden"
    with pytest.raises(ValidationError):
        NodeSummary.model_validate(payload)
