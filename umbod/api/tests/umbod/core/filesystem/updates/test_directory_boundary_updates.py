import pytest

from umbod.core.filesystem import AccessGrant, InvalidMove, Permission, RootParent
from umbod.core.filesystem.authorization import PermissionDenied, VerifiedIdentityResolver
from umbod.core.filesystem.models import DirectoryInheritance
from umbod.core.filesystem.updates import NodeChanges, NodeUpdateService
from tests.umbod.core.filesystem.test_authorized_content import ContentContext, caller, metadata, stream
from tests.umbod.core.filesystem.test_authorized_content import content_context as content_context
from tests.umbod.core.filesystem.test_effective_permissions import principal
from tests.umbod.core.filesystem.test_verified_identity import snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["into", "out", "between", "boundary", "contains"])
async def test_zone_violation_rejects_entire_owner_move_without_disclosing_descendants(
    content_context: ContentContext, case: str,
) -> None:
    context = content_context
    origin = await context.creation.create_directory(caller(), context.root_id, "origin", metadata())
    target = await context.creation.create_directory(caller(), context.root_id, "target", metadata())
    subtree = await context.creation.create_directory(caller(), origin.id, "subtree", metadata())
    middle = await context.creation.create_directory(caller(), subtree.id, "middle", metadata())
    hidden = await context.creation.create_directory(caller(), middle.id, "hidden", metadata())
    boundaries = {
        "into": (target,), "out": (origin,), "between": (origin, target),
        "boundary": (subtree,), "contains": (hidden,),
    }
    for node in boundaries[case]:
        await context.policies.set_inheritance(node.id, DirectoryInheritance.INDEPENDENT)
    service = NodeUpdateService(VerifiedIdentityResolver(), context.transactions)
    before = await context.namespace.get_node(subtree.id)
    patch = NodeChanges(name="changed", parent_id=target.id, metadata={"attributes": {"tag": "x"}}).to_core_patch()
    with pytest.raises(InvalidMove) as rejection:
        await service.update_node(caller(), subtree.id, patch, expected_revision=subtree.revision)
    assert str(hidden.id) not in str(rejection.value) and hidden.name not in str(rejection.value)
    assert await context.namespace.get_node(subtree.id) == before
    for node in boundaries[case]:
        await context.policies.set_inheritance(node.id, DirectoryInheritance.INHERIT)
    moved = await service.update_node(caller(), subtree.id, patch, expected_revision=subtree.revision)
    assert moved.parent_id == target.id


@pytest.mark.asyncio
async def test_boundary_rename_and_ordinary_move_in_one_zone_succeed(content_context: ContentContext) -> None:
    context = content_context
    boundary = await context.creation.create_directory_with_inheritance(caller(), context.root_id, "zone", metadata(), DirectoryInheritance.INDEPENDENT)
    folder = await context.creation.create_directory(caller(), boundary.id, "folder", metadata())
    file = await context.creation.create_file(caller(), boundary.id, "file", metadata())
    service = NodeUpdateService(VerifiedIdentityResolver(), context.transactions)
    renamed = await service.update_node(
        caller(), boundary.id, NodeChanges(name="renamed").to_core_patch(), expected_revision=boundary.revision,
    )
    assert renamed.name == "renamed"
    moved = await service.update_node(
        caller(), file.id, NodeChanges(parent_id=folder.id).to_core_patch(), expected_revision=file.revision,
    )
    assert moved.parent_id == folder.id


@pytest.mark.asyncio
async def test_direct_writer_mutation_results_do_not_reveal_hidden_parent(content_context: ContentContext) -> None:
    context = content_context
    folder = await context.creation.create_directory_with_inheritance(
        caller(), context.root_id, "hidden", metadata(), DirectoryInheritance.INDEPENDENT,
    )
    file = await context.creation.create_file(caller(), folder.id, "file", metadata())
    await context.policies.add_grant(AccessGrant(
        node_id=file.id, principal=principal("bob"), permissions={Permission.DISCOVER, Permission.WRITE}, recursive=False,
    ))
    writer = snapshot("bob", "issuer", ("team",))
    service = NodeUpdateService(VerifiedIdentityResolver(), context.transactions)
    with pytest.raises(PermissionDenied):
        await service.update_node(
            writer, file.id, NodeChanges(name="renamed").to_core_patch(), expected_revision=file.revision,
        )
    updated = await service.update_node(
        writer, file.id, NodeChanges(metadata={"attributes": {"tag": "x"}}).to_core_patch(), expected_revision=file.revision,
    )
    assert isinstance(updated.parent_id, RootParent)
    replaced = await context.service.replace_content(writer, file.id, stream(b"data"), expected_revision=updated.revision)
    assert isinstance(replaced.parent_id, RootParent)
    assert (await context.namespace.get_node(file.id)).parent_id == folder.id
