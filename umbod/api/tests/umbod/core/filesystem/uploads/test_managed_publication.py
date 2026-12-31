import asyncio
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio

from tests.support.filesystem.namespaces import set_shared_access
from tests.umbod.core.filesystem.test_authorized_content import caller, metadata, stream
from tests.umbod.core.filesystem.test_authorized_content import content_context as content_context
from tests.umbod.core.filesystem.test_external_uploads import external_service
from tests.umbod.core.filesystem.test_upload_sessions import UploadContext
from tests.umbod.core.filesystem.test_upload_sessions import uploads as uploads
from tests.umbod.core.permissions.connector_grants.service_target import ServiceAdapter, service_registry
from umbod.core.filesystem import ByteStream, RevisionConflict
from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.filesystem.authorization.binding import TransferAuthority
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.filesystem.models import (
    AccessGrant, DirectoryInheritance, NodeUpdate, Permission, RootParent, managed_principal,
)
from umbod.core.filesystem.stores.uploads import DatabaseUploadTransactions
from umbod.core.filesystem.uploads.errors import UploadConflict
from umbod.core.filesystem.uploads.models import ExternalTransfer, NoExpectedChecksum, UploadSession
from umbod.core.filesystem.activation import replace_activation
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import ManagedCredential, TargetPolicy
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.persistence import PersistenceRuntime, TransactionMode


class _Writer(ServiceAdapter):
    policy = TargetPolicy(administration="replacement", domains=frozenset({"filesystem"}), opt_in=frozenset())


class _Peer(_Writer):
    kind = "peer_test"


@pytest.fixture
def adapter() -> _Writer:
    return _Writer()


@pytest_asyncio.fixture
async def writer(uploads: UploadContext, adapter: _Writer) -> ManagedFilesystemCaller:
    database = uploads.content.database
    group = await DatabaseGroupInstanceLookup(database).find_group_instance("team")
    assert group is not None
    target = await adapter.create(database, uuid4().hex, (group,))
    credential = ManagedCredential(target, adapter.credential_id, "umbod:mcp")
    return ManagedFilesystemCaller(credential, service_registry(adapter), "issuer")


@pytest_asyncio.fixture
async def item_grant(uploads: UploadContext, writer: ManagedFilesystemCaller) -> AccessGrant:
    context = uploads.content
    folder = await context.creation.create_directory(caller(), context.root_id, "folder", metadata())
    await set_shared_access(context.database, context.root_id, writable=False, discoverable=False)
    async with context.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await replace_activation(
            session, writer.credential.target, previous=(True, False),
            enabled=True, node_shares_enabled=True, registry=writer.registry,
        )
    return AccessGrant(
        node_id=folder.id, principal=managed_principal(writer.credential.target, writer.issuer),
        permissions={Permission.DISCOVER, Permission.WRITE}, recursive=True,
    )


@pytest.mark.asyncio
async def test_exact_parent_grant_allows_owner_publication_only_while_writable(
    uploads: UploadContext, writer: ManagedFilesystemCaller, item_grant: AccessGrant,
) -> None:
    context = uploads.content
    service = uploads.service
    exact = item_grant.model_copy(update={"recursive": False})
    with pytest.raises(PermissionDenied):
        await service.begin(writer, item_grant.node_id, "notes", metadata(), 1)
    await context.policies.add_grant(exact)
    upload = await service.begin(writer, item_grant.node_id, "notes", metadata(), 1)
    await service.put(writer, upload.id, "application/octet-stream", stream(b"x"))
    await context.policies.remove_grant(item_grant.node_id, exact.principal)
    with pytest.raises(PermissionDenied):
        await service.complete_verified(writer, upload.id)
    assert await context.namespace.list_children(item_grant.node_id) == []
    await context.policies.add_grant(exact)
    published = await service.complete_verified(writer, upload.id)
    assert (await context.policies.get_owner(published.node.id)).owner == exact.principal
    assert not await context.policies.list_grants(published.node.id)
    await context.policies.remove_grant(item_grant.node_id, exact.principal)
    download = await context.service.open_download(writer, published.node.id)
    assert b"".join([chunk async for chunk in download.data]) == b"x"
    with pytest.raises(PermissionDenied):
        await service.get(writer, upload.id)


@pytest.mark.asyncio
async def test_exact_content_access_redacts_parent_and_rechecks_revocation_after_bytes(
    uploads: UploadContext, writer: ManagedFilesystemCaller, item_grant: AccessGrant,
) -> None:
    context = uploads.content
    file = await context.creation.create_file(caller(), item_grant.node_id, "notes", metadata())
    grant = item_grant.model_copy(update={"node_id": file.id, "recursive": False})
    await context.policies.add_grant(grant)
    updated = await context.service.replace_content(writer, file.id, stream(b"old"), expected_revision=file.revision)
    assert isinstance(updated.parent_id, RootParent)
    await context.policies.add_grant(grant.model_copy(update={"permissions": grant.permissions | {Permission.READ}}))
    download = await context.service.open_download(writer, file.id)
    assert isinstance(download.node.parent_id, RootParent)
    assert b"".join([chunk async for chunk in download.data]) == b"old"

    async def revoke() -> ByteStream:
        yield b"new"
        await context.policies.remove_grant(file.id, grant.principal)

    with pytest.raises(PermissionDenied):
        await asyncio.wait_for(context.service.replace_content(
            writer, file.id, revoke(), expected_revision=updated.revision,
        ), 5)
    assert (await context.namespace.get_node(file.id)).revision == updated.revision
    with pytest.raises(PermissionDenied):
        await context.service.require_current_read(writer, file.id, expected_revision=updated.revision)


@pytest.mark.asyncio
async def test_moving_a_still_writable_destination_invalidates_staged_upload(
    uploads: UploadContext, writer: ManagedFilesystemCaller,
) -> None:
    context = uploads.content
    folder = await context.creation.create_directory(caller(), context.root_id, "folder", metadata())
    target = await context.creation.create_directory(caller(), context.root_id, "target", metadata())
    upload = await uploads.service.begin(writer, folder.id, "notes", metadata(), 1)
    await uploads.service.put(writer, upload.id, "application/octet-stream", stream(b"x"))
    await context.namespace.update_details(
        folder.id, details=NodeUpdate(name=folder.name, parent_id=target.id, metadata=folder.metadata),
        expected_revision=folder.revision,
    )
    with pytest.raises(PermissionDenied):
        await uploads.service.complete_verified(writer, upload.id)
    assert await context.namespace.list_children(folder.id) == []


@pytest.mark.asyncio
async def test_completed_upload_cannot_replay_stale_placement(
    uploads: UploadContext, writer: ManagedFilesystemCaller,
) -> None:
    context = uploads.content
    target = await context.creation.create_directory(caller(), context.root_id, "target", metadata())
    upload = await uploads.service.begin(writer, context.root_id, "notes", metadata(), 1)
    await uploads.service.put(writer, upload.id, "application/octet-stream", stream(b"x"))
    file = (await uploads.service.complete_verified(writer, upload.id)).node
    assert (await uploads.service.complete_verified(writer, upload.id)).node == file
    await context.namespace.update_details(
        file.id, details=NodeUpdate(name=file.name, parent_id=target.id, metadata=file.metadata),
        expected_revision=file.revision,
    )
    with pytest.raises(PermissionDenied):
        await uploads.service.complete_verified(writer, upload.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("difference", ["credential", "kind"])
async def test_valid_writer_cannot_resume_another_issuance(
    uploads: UploadContext, writer: ManagedFilesystemCaller, difference: str,
) -> None:
    service = uploads.service
    upload = await service.begin(writer, uploads.content.root_id, "notes", metadata(), 1)
    assert upload.owner == managed_principal(writer.credential.target, writer.issuer)
    adapter = _Writer()
    if difference == "kind":
        adapter = _Peer()
        adapter.credential_id = writer.credential.credential_id
        database = uploads.content.database
        group = await DatabaseGroupInstanceLookup(database).find_group_instance("team")
        assert group is not None
        await adapter.create(database, writer.credential.target.target_id, (group,))
    target = GrantTarget(kind=adapter.kind, target_id=writer.credential.target.target_id)
    credential = ManagedCredential(target, adapter.credential_id, writer.credential.audience)
    peer = replace(writer, credential=credential, registry=service_registry(adapter))
    other = await service.begin(peer, uploads.content.root_id, "other", metadata(), 1)
    assert (other.owner == upload.owner) == (difference == "credential")
    with pytest.raises(PermissionDenied):
        await service.put(peer, upload.id, "application/octet-stream", stream(b"y"))
    await service.put(writer, upload.id, "application/octet-stream", stream(b"x"))
    with pytest.raises(PermissionDenied):
        await service.complete_verified(peer, upload.id)
    result = await service.complete_verified(writer, upload.id)
    assert (await uploads.content.policies.get_owner(result.node.id)).owner == upload.owner
    with pytest.raises(PermissionDenied):
        await service.complete_verified(peer, upload.id)
    download = await uploads.content.service.open_download(peer, result.node.id)
    assert b"".join([chunk async for chunk in download.data]) == b"x"


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["inline", "delegated"])
async def test_rotation_during_transfer_invalidates_both_old_and_new_session_claims(
    uploads: UploadContext, writer: ManagedFilesystemCaller, adapter: _Writer, transport: str,
) -> None:
    service = uploads.service

    async def rotate() -> ByteStream:
        yield b"x"
        adapter.credential_id = uuid4().hex

    if transport == "delegated":
        delegated = await service.begin_delegated(
            writer, uploads.content.root_id, "notes", metadata(), 1, NoExpectedChecksum(),
        )
        upload = delegated.session
        with pytest.raises(PermissionDenied):
            await service.put_delegated(
                upload.id, delegated.token, "application/octet-stream", rotate(),
                authority=TransferAuthority(registry=writer.registry, issuer=writer.issuer),
            )
    else:
        upload = await service.begin(writer, uploads.content.root_id, "notes", metadata(), 1)
        with pytest.raises(PermissionDenied):
            await service.put(writer, upload.id, "application/octet-stream", rotate())
    renewed = replace(writer, credential=replace(writer.credential, credential_id=adapter.credential_id))
    with pytest.raises(PermissionDenied):
        await service.get(renewed, upload.id)
    assert await uploads.content.namespace.list_children(uploads.content.root_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["transfer", "completion"])
async def test_downgrade_prevents_publication(
    uploads: UploadContext, writer: ManagedFilesystemCaller, during: str,
) -> None:
    context = uploads.content
    service = uploads.service
    upload = await service.begin(writer, context.root_id, "notes", metadata(), 1)

    async def downgrade() -> ByteStream:
        yield b"x"
        await set_shared_access(context.database, context.root_id, writable=False, discoverable=True)

    if during == "transfer":
        with pytest.raises(PermissionDenied):
            await asyncio.wait_for(service.put(writer, upload.id, "application/octet-stream", downgrade()), 5)
    else:
        await service.put(writer, upload.id, "application/octet-stream", stream(b"x"))
        await set_shared_access(context.database, context.root_id, writable=False, discoverable=True)
    with pytest.raises(PermissionDenied):
        await service.complete_verified(writer, upload.id)
    assert await context.namespace.list_children(context.root_id) == []
    await set_shared_access(context.database, context.root_id, writable=True, discoverable=True)
    current = await service.get(writer, upload.id)
    assert current.progress.status == ("pending" if during == "transfer" else "uploaded")


@pytest.mark.asyncio
async def test_read_fence_rejects_replaced_or_revoked_content(
    uploads: UploadContext, writer: ManagedFilesystemCaller,
) -> None:
    context = uploads.content
    service = context.service
    node = await service.upload(caller(), context.root_id, "notes", metadata(), stream(b"old"))
    download = await service.open_download(writer, node.id)
    assert b"".join([chunk async for chunk in download.data]) == b"old"
    await service.require_current_read(writer, node.id, expected_revision=node.revision)
    await service.replace_content(writer, node.id, stream(b"new"), expected_revision=node.revision)
    with pytest.raises(RevisionConflict):
        await service.require_current_read(writer, node.id, expected_revision=node.revision)
    current = await service.open_download(writer, node.id)
    await set_shared_access(context.database, context.root_id, writable=False, discoverable=False)
    with pytest.raises(PermissionDenied):
        await service.require_current_read(writer, node.id, expected_revision=current.node.revision)
    with pytest.raises(PermissionDenied):
        await service.open_download(writer, node.id)


@pytest.mark.asyncio
async def test_revocation_during_replacement_preserves_human_owned_revision(
    uploads: UploadContext, writer: ManagedFilesystemCaller,
) -> None:
    context = uploads.content
    service = context.service
    node = await service.upload(caller(), context.root_id, "notes", metadata(), stream(b"old"))

    async def revoked() -> ByteStream:
        yield b"new"
        await set_shared_access(context.database, context.root_id, writable=False, discoverable=True)

    with pytest.raises(PermissionDenied):
        await asyncio.wait_for(service.replace_content(writer, node.id, revoked(), expected_revision=node.revision), 5)
    download = await service.open_download(writer, node.id)
    assert download.node == node
    assert b"".join([chunk async for chunk in download.data]) == b"old"


@pytest.mark.asyncio
async def test_managed_writer_cannot_use_human_rest_entrypoints(
    uploads: UploadContext, writer: ManagedFilesystemCaller,
) -> None:
    context = uploads.content
    node = await context.service.upload(caller(), context.root_id, "notes", metadata(), stream(b"x"))
    with pytest.raises(PermissionDenied):
        await context.service.prepare_download(writer, node.id)
    upload = await uploads.service.begin(writer, context.root_id, "new", metadata(), 1)
    with pytest.raises(PermissionDenied):
        await uploads.service.complete(writer, upload.id)


@pytest.mark.asyncio
async def test_managed_capability_rechecks_issuer_and_write_before_and_after_io(
    uploads: UploadContext, writer: ManagedFilesystemCaller, item_grant: AccessGrant,
) -> None:
    service, context = uploads.service, uploads.content
    authority = TransferAuthority(registry=writer.registry, issuer=writer.issuer)
    await context.policies.add_grant(item_grant)
    delegated = await service.begin_delegated(writer, item_grant.node_id, "notes", metadata(), 1, NoExpectedChecksum())
    upload_id = delegated.session.id
    args = upload_id, delegated.token, "application/octet-stream"

    async def revoke() -> ByteStream:
        await context.policies.remove_grant(item_grant.node_id, item_grant.principal)
        yield b"x"

    with pytest.raises(UploadConflict):
        await service.put(writer, upload_id, "application/octet-stream", stream(b"x"))
    with pytest.raises(PermissionDenied):
        await service.put_delegated(*args, stream(b"x"), authority=replace(authority, issuer="foreign"))
    with pytest.raises(PermissionDenied):
        await asyncio.wait_for(service.put_delegated(*args, revoke(), authority=authority), 5)
    with pytest.raises(PermissionDenied):
        await service.put_delegated(*args, stream(b"x"), authority=authority)
    await context.policies.add_grant(item_grant)
    assert (await service.get(writer, upload_id)).progress.status == "pending"
    await service.put_delegated(*args, stream(b"x"), authority=authority)
    with pytest.raises(UploadConflict):
        await service.put_delegated(*args, stream(b"x"), authority=authority)
    uploads.clock.current += timedelta(minutes=16)
    published = await service.complete_verified(writer, upload_id)
    assert (await context.policies.get_owner(published.node.id)).owner == item_grant.principal
    assert (await service.complete_verified(writer, upload_id)).node == published.node


@pytest.mark.asyncio
async def test_zone_change_invalidates_managed_session_even_with_exact_write(
    uploads: UploadContext, writer: ManagedFilesystemCaller, item_grant: AccessGrant,
) -> None:
    await uploads.content.policies.add_grant(item_grant)
    upload = await uploads.service.begin(writer, item_grant.node_id, "notes", metadata(), 1)
    await uploads.service.put(writer, upload.id, "application/octet-stream", stream(b"x"))
    await uploads.content.policies.set_inheritance(item_grant.node_id, DirectoryInheritance.INDEPENDENT)
    with pytest.raises(PermissionDenied):
        await uploads.service.complete_verified(writer, upload.id)
    assert not await uploads.content.namespace.list_children(item_grant.node_id)


@pytest.mark.asyncio
async def test_legacy_managed_payload_decodes_but_cannot_resume(
    uploads: UploadContext, writer: ManagedFilesystemCaller,
) -> None:
    upload = await uploads.service.begin(writer, uploads.content.root_id, "notes", metadata(), 1)
    payload = upload.model_dump(mode="json")
    payload["delegated_transfer"] = {"kind": "managed", "parent_revision": 1}
    legacy = UploadSession.model_validate(payload)
    async with DatabaseUploadTransactions(uploads.content.database).transaction() as transaction:
        await transaction.uploads.save(legacy)
    with pytest.raises(PermissionDenied):
        await uploads.service.get(writer, upload.id)


@pytest.mark.asyncio
async def test_external_verification_rechecks_managed_write_and_replays_only_for_current_issuance(
    uploads: UploadContext, writer: ManagedFilesystemCaller, adapter: _Writer, filesystem_runtime: PersistenceRuntime,
) -> None:
    service, content = external_service(uploads, filesystem_runtime)
    context = uploads.content
    upload = await service.begin_transfer(writer, context.root_id, "notes", metadata(), 1, NoExpectedChecksum())
    assert isinstance(upload.mechanism, ExternalTransfer)
    await service.transfer_instructions(upload)
    content.objects[upload.mechanism.storage_key] = (b"x", "application/octet-stream")
    with pytest.raises(UploadConflict):
        await service.put(writer, upload.id, "application/octet-stream", stream(b"x"))

    async def revoke() -> None:
        await set_shared_access(context.database, context.root_id, writable=False, discoverable=True)

    original = content.before_verify
    content.before_verify = revoke
    with pytest.raises(PermissionDenied):
        await asyncio.wait_for(service.complete_verified(writer, upload.id), 5)
    assert not await context.namespace.list_children(context.root_id)
    content.before_verify = original
    await set_shared_access(context.database, context.root_id, writable=True, discoverable=True)
    uploads.clock.current += timedelta(minutes=16)
    completed = await service.complete_verified(writer, upload.id)
    assert (await context.policies.get_owner(completed.node.id)).owner == upload.owner
    assert (await service.complete_verified(writer, upload.id)).node == completed.node
    assert content.verifications == 2
    adapter.credential_id = uuid4().hex
    renewed = replace(writer, credential=replace(writer.credential, credential_id=adapter.credential_id))
    for caller_identity in (writer, renewed):
        with pytest.raises(PermissionDenied):
            await service.complete_verified(caller_identity, upload.id)
