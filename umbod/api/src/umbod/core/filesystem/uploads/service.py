import hashlib
import hmac
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import anyio

from umbod.core.callers import CallerSnapshot

from ..authorization import FilesystemIdentityResolver, PermissionDenied, ResolvedIdentity
from ..authorization.binding import ManagedBinding, TransferAuthority
from ..authorization.managed import (
    FilesystemCaller, FilesystemIdentity, ManagedFilesystemCaller, ManagedNamespaceIdentity, authorized_identity,
)
from ..authorization.service import ManagedNodeAccess, managed_node_access
from ..browsing import summary
from ..content.errors import UploadTooLarge
from ..content.operations import publish_file, require_access, require_destination, require_human
from ..errors import MissingNode
from ..models import NodeId, NodeMetadata, Permission
from ..namespace import require_directory, validate_name
from ..ports import ByteStream, ContentDriver
from ..transactions import WriteTransactions
from .errors import (
    UploadChecksumMismatch, UploadConflict, UploadExpired, UploadLengthMismatch,
    UploadMediaTypeMismatch, UploadReceiptUnavailable,
)
from .models import (
    ApiTransfer, AvailableTransfer, ChecksumExpectation, ClaimedTransfer, CompletedUpload, ConsumedTransfer,
    DelegatedTransfer, DelegatedUpload, ExpectedChecksum, ManagedTransfer, NoDelegatedTransfer,
    ExternalTransfer, ExternalTransferRequest, ExternalTransferInstructions, UnavailableExternalTransfer,
    NoExpectedChecksum, PendingUpload, TransferGrant, TransferMechanism, UploadCompletion, UploadedContent,
    UploadSession, VerifiedReceipt,
)
from .ports import ExternalUploadTransfer, UploadClock, UploadTransaction, UploadTransactions


async def _managed_destination(identity: ManagedNamespaceIdentity, parent_id: NodeId) -> ManagedNodeAccess:
    parent, = await managed_node_access(identity, (parent_id,))
    if Permission.WRITE not in parent.authority.permissions:
        raise PermissionDenied()
    require_directory(parent.node)
    return parent


class SystemUploadClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class UploadService:
    def __init__(
        self, resolver: FilesystemIdentityResolver, transactions: UploadTransactions,
        content: ContentDriver, max_upload_bytes: int, clock: UploadClock,
        ttl: timedelta,
    ) -> None:
        if max_upload_bytes < 0 or ttl <= timedelta(0):
            raise ValueError("Invalid upload limits")
        self._transactions = WriteTransactions(transactions.transaction, resolver)
        self._content = content
        self._max_upload_bytes = max_upload_bytes
        self._clock = clock
        self._ttl = ttl

    async def begin(
        self, snapshot: FilesystemCaller, parent_id: NodeId, name: str,
        metadata: NodeMetadata, size_bytes: int,
    ) -> UploadSession:
        return await self._begin(
            snapshot, parent_id, name, metadata, size_bytes, NoExpectedChecksum(), NoDelegatedTransfer(),
        )

    @property
    def supports_external_transfer(self) -> bool:
        return isinstance(self._content, ExternalUploadTransfer)

    async def begin_transfer(
        self, snapshot: FilesystemCaller, parent_id: NodeId, name: str,
        metadata: NodeMetadata, size_bytes: int, expected_checksum: ChecksumExpectation,
    ) -> UploadSession:
        grant: TransferMechanism = NoDelegatedTransfer()
        if isinstance(self._content, ExternalUploadTransfer):
            if size_bytes > self._content.max_transfer_bytes:
                raise UploadTooLarge()
            grant = ExternalTransfer(
                storage_key=uuid4().hex,
                expires_at=self._clock.now() + min(self._ttl, timedelta(minutes=15)),
            )
        return await self._begin(snapshot, parent_id, name, metadata, size_bytes, expected_checksum, grant)

    def _transfer_request(self, upload: UploadSession) -> ExternalTransferRequest:
        transfer = upload.mechanism
        if not isinstance(transfer, ExternalTransfer):
            raise UploadConflict()
        content_type = upload.metadata.content_type
        return ExternalTransferRequest(
            transfer=transfer, size_bytes=upload.size_bytes,
            content_type=content_type if isinstance(content_type, str) else "application/octet-stream",
        )

    async def transfer_instructions(self, upload: UploadSession) -> ExternalTransferInstructions | UnavailableExternalTransfer:
        if not isinstance(self._content, ExternalUploadTransfer):
            raise UploadConflict()
        request = self._transfer_request(upload)
        if isinstance(upload.progress, CompletedUpload):
            return UnavailableExternalTransfer(reason="completed")
        if self._clock.now() >= request.transfer.expires_at:
            return UnavailableExternalTransfer(reason="expired")
        return await self._content.prepare_transfer(request)

    async def begin_delegated(
        self, snapshot: FilesystemCaller, parent_id: NodeId, name: str,
        metadata: NodeMetadata, size_bytes: int, expected_checksum: ChecksumExpectation,
    ) -> DelegatedUpload:
        token = secrets.token_urlsafe(32)
        grant = ApiTransfer(
            token_digest=hashlib.sha256(token.encode("ascii")).hexdigest(),
            expires_at=self._clock.now() + min(self._ttl, timedelta(minutes=15)),
            state=AvailableTransfer(),
        )
        upload = await self._begin(snapshot, parent_id, name, metadata, size_bytes, expected_checksum, grant)
        return DelegatedUpload(session=upload, expires_at=min(grant.expires_at, upload.expires_at), token=token)

    async def _begin(
        self, snapshot: FilesystemCaller, parent_id: NodeId, name: str,
        metadata: NodeMetadata, size_bytes: int, expected_checksum: ChecksumExpectation,
        mechanism: TransferMechanism,
    ) -> UploadSession:
        async with self._transactions.authorized(snapshot) as (session, identity):
            grant: TransferGrant
            if isinstance(identity, ManagedNamespaceIdentity) and isinstance(snapshot, ManagedFilesystemCaller):
                parent = await _managed_destination(identity, parent_id)
                grant = ManagedTransfer(
                    kind="managed_v2", binding=ManagedBinding.capture(snapshot), mechanism=mechanism,
                    parent_revision=parent.node.revision, namespace_id=parent.authority.policy.id,
                    zone=parent.authority.zone,
                )
            elif isinstance(identity, ResolvedIdentity) and isinstance(snapshot, CallerSnapshot):
                await require_destination(session, identity, parent_id)
                if isinstance(mechanism, ApiTransfer):
                    grant = DelegatedTransfer(
                        identity=snapshot if snapshot.direct_grants_allowed else identity,
                        token_digest=mechanism.token_digest,
                        expires_at=mechanism.expires_at, state=mechanism.state,
                    )
                else:
                    grant = mechanism
            else:
                raise PermissionDenied()
            validate_name(name)
            if size_bytes < 0:
                raise UploadLengthMismatch()
            if size_bytes > self._max_upload_bytes:
                raise UploadTooLarge()
            upload = UploadSession(
                id=uuid4(), owner=identity.actor, parent_id=parent_id, name=name,
                metadata=metadata, size_bytes=size_bytes,
                expires_at=self._clock.now() + self._ttl, progress=PendingUpload(),
                expected_checksum=expected_checksum, delegated_transfer=grant,
            )
            await session.uploads.save(upload)
            return upload

    async def _authorize(
        self, session: UploadTransaction, identity: FilesystemIdentity, upload: UploadSession,
    ) -> None:
        if upload.owner != identity.actor:
            raise PermissionDenied()
        grant = upload.delegated_transfer
        if isinstance(identity, ManagedNamespaceIdentity):
            if not isinstance(grant, ManagedTransfer):
                raise PermissionDenied()
            binding = grant.binding
            if (
                binding.issuer != identity.issuer or binding.target != identity.credential.target
                or binding.credential_id != identity.credential.credential_id
                or binding.audience != identity.credential.audience
            ):
                raise PermissionDenied()
            parent = await _managed_destination(identity, upload.parent_id)
            if (
                grant.parent_revision != parent.node.revision or grant.zone != parent.authority.zone
                or grant.namespace_id != parent.authority.policy.id
            ):
                raise PermissionDenied()
            if isinstance(upload.progress, CompletedUpload):
                await self._require_result(session, identity, upload.progress, upload.parent_id)
        else:
            if not isinstance(grant, (NoDelegatedTransfer, DelegatedTransfer, ExternalTransfer)):
                raise PermissionDenied()
            await require_destination(session, identity, upload.parent_id)
        if not isinstance(upload.progress, CompletedUpload) and self._clock.now() >= upload.expires_at:
            raise UploadExpired()

    async def _require_result(
        self, session: UploadTransaction, identity: FilesystemIdentity, completed: CompletedUpload, parent_id: NodeId,
    ) -> None:
        published = completed.node
        await require_access(session, identity, published.id, Permission.READ)
        try:
            current = await session.namespace.get_node(published.id)
        except MissingNode:
            raise PermissionDenied() from None
        if published.parent_id != parent_id or summary(current) != published:
            raise PermissionDenied()

    async def _load(
        self, session: UploadTransaction, identity: FilesystemIdentity, upload_id: UUID,
    ) -> UploadSession:
        upload = await session.uploads.get(upload_id)
        if upload is None or upload.id != upload_id:
            raise PermissionDenied()
        await self._authorize(session, identity, upload)
        return upload

    async def get(self, snapshot: FilesystemCaller, upload_id: UUID) -> UploadSession:
        async with self._transactions.authorized(snapshot) as (session, identity):
            return await self._load(session, identity, upload_id)

    async def _bounded(self, data: ByteStream, declared_size: int) -> ByteStream:
        size = 0
        async for chunk in data:
            size += len(chunk)
            if size > self._max_upload_bytes or size > declared_size:
                raise UploadTooLarge()
            yield chunk
        if size != declared_size:
            raise UploadLengthMismatch()

    async def put(
        self, snapshot: FilesystemCaller, upload_id: UUID, content_type: str, data: ByteStream,
    ) -> None:
        upload = await self.get(snapshot, upload_id)
        if not isinstance(upload.mechanism, NoDelegatedTransfer):
            raise UploadConflict()
        if isinstance(upload.progress, CompletedUpload):
            raise UploadConflict()
        expected_type = upload.metadata.content_type
        if not isinstance(expected_type, str):
            expected_type = "application/octet-stream"
        if content_type != expected_type:
            raise UploadMediaTypeMismatch()
        staged = await self._stage(upload, data)
        async with self._transactions.authorized(snapshot) as (session, identity):
            current = await self._load(session, identity, upload_id)
            if current.delegated_transfer != upload.delegated_transfer or isinstance(current.progress, CompletedUpload):
                raise UploadConflict()
            await session.uploads.save(current.model_copy(update={"progress": staged}))

    def _verify_checksum(self, upload: UploadSession, staged: UploadedContent) -> None:
        if staged.content.size != upload.size_bytes or (
            isinstance(staged.receipt, VerifiedReceipt) and staged.receipt.size_bytes != upload.size_bytes
        ):
            raise UploadLengthMismatch()
        expected = upload.expected_checksum
        if isinstance(expected, ExpectedChecksum):
            if not isinstance(staged.receipt, VerifiedReceipt) or staged.receipt.sha256 != expected.sha256:
                raise UploadChecksumMismatch()

    async def _stage(self, upload: UploadSession, data: ByteStream) -> UploadedContent:
        digest = hashlib.sha256()

        async def hashed() -> ByteStream:
            async for chunk in self._bounded(data, upload.size_bytes):
                digest.update(chunk)
                yield chunk

        content = await self._content.put(hashed())
        staged = UploadedContent(
            content=content,
            receipt=VerifiedReceipt(size_bytes=content.size, sha256=digest.hexdigest()),
        )
        self._verify_checksum(upload, staged)
        return staged

    @asynccontextmanager
    async def _delegated(
        self, upload_id: UUID, token: str, authority: TransferAuthority,
    ) -> AsyncIterator[tuple[UploadTransaction, UploadSession, ApiTransfer]]:
        async with self._transactions.transaction() as transaction:
            upload = await transaction.uploads.get(upload_id)
            if upload is None or upload.id != upload_id:
                raise PermissionDenied()
            grant = upload.mechanism
            if (
                not isinstance(grant, ApiTransfer) or len(token) != 43 or not token.isascii()
                or not hmac.compare_digest(hashlib.sha256(token.encode("ascii")).hexdigest(), grant.token_digest)
                or self._clock.now() >= min(grant.expires_at, upload.expires_at)
            ):
                raise PermissionDenied()
            if isinstance(grant, DelegatedTransfer):
                binding = grant.identity
            elif isinstance(upload.delegated_transfer, ManagedTransfer):
                binding = upload.delegated_transfer.binding.resolve(authority.registry, authority.issuer)
            else:
                raise PermissionDenied()
            if isinstance(binding, ResolvedIdentity):
                await self._authorize(transaction, binding, upload)
                yield transaction, upload, grant
            else:
                async with authorized_identity(self._transactions.resolver, binding, transaction.access_control) as identity:
                    await self._authorize(transaction, identity, upload)
                    yield transaction, upload, grant
            if self._clock.now() >= min(grant.expires_at, upload.expires_at):
                raise PermissionDenied()

    async def _release_claim(self, upload_id: UUID, claim_id: UUID) -> None:
        with anyio.CancelScope(shield=True):
            async with self._transactions.transaction() as transaction:
                upload = await transaction.uploads.get(upload_id)
                if upload is None or upload.id != upload_id:
                    return
                grant = upload.mechanism
                if isinstance(grant, ApiTransfer) and grant.state == ClaimedTransfer(claim_id=claim_id):
                    await transaction.uploads.save(upload.transition(grant, AvailableTransfer()))

    async def put_delegated(
        self, upload_id: UUID, token: str, content_type: str, data: ByteStream, *, authority: TransferAuthority,
    ) -> None:
        claim = ClaimedTransfer(claim_id=uuid4())
        try:
            async with self._delegated(upload_id, token, authority) as (transaction, upload, grant):
                if not isinstance(grant.state, AvailableTransfer) or not isinstance(upload.progress, PendingUpload):
                    raise UploadConflict()
                expected_type = upload.metadata.content_type
                if content_type != (expected_type if isinstance(expected_type, str) else "application/octet-stream"):
                    raise UploadMediaTypeMismatch()
                claimed = upload.transition(grant, claim)
                await transaction.uploads.save(claimed)
            staged = await self._stage(upload, data)
            async with self._delegated(upload_id, token, authority) as (transaction, current, current_grant):
                if current != claimed:
                    raise UploadConflict()
                consumed = current.transition(current_grant, ConsumedTransfer())
                await transaction.uploads.save(consumed.model_copy(update={"progress": staged}))
        except BaseException:
            await self._release_claim(upload_id, claim.claim_id)
            raise

    async def complete(self, snapshot: CallerSnapshot, upload_id: UUID) -> UploadCompletion:
        require_human(snapshot)
        return await self._complete(snapshot, upload_id, False)

    async def complete_verified(self, snapshot: FilesystemCaller, upload_id: UUID) -> UploadCompletion:
        return await self._complete(snapshot, upload_id, True)

    async def _verify_external(
        self, snapshot: FilesystemCaller, upload_id: UUID,
    ) -> tuple[UploadSession, UploadedContent] | PendingUpload:
        if not isinstance(self._content, ExternalUploadTransfer):
            return PendingUpload()
        upload = await self.get(snapshot, upload_id)
        if not isinstance(upload.mechanism, ExternalTransfer) or not isinstance(upload.progress, PendingUpload):
            return PendingUpload()
        if upload.size_bytes > self._max_upload_bytes:
            raise UploadTooLarge()
        request = self._transfer_request(upload)
        verified = await self._content.verify_transfer(request)
        if verified.content.key != request.transfer.storage_key or not isinstance(verified.receipt, VerifiedReceipt):
            raise UploadReceiptUnavailable()
        self._verify_checksum(upload, verified)
        return upload, verified

    async def _complete(
        self, snapshot: FilesystemCaller, upload_id: UUID, require_verified_receipt: bool,
    ) -> UploadCompletion:
        external = await self._verify_external(snapshot, upload_id)
        async with self._transactions.authorized(snapshot) as (session, identity):
            upload = await self._load(session, identity, upload_id)
            if isinstance(upload.mechanism, ExternalTransfer) and not isinstance(upload.progress, CompletedUpload):
                if isinstance(external, PendingUpload):
                    raise UploadConflict()
                initial, verified = external
                if initial != upload:
                    raise UploadConflict()
                upload = upload.model_copy(update={"progress": verified})
            if (
                require_verified_receipt and isinstance(upload.progress, (UploadedContent, CompletedUpload))
                and not isinstance(upload.progress.receipt, VerifiedReceipt)
            ):
                raise UploadReceiptUnavailable()
            if isinstance(upload.progress, CompletedUpload):
                if isinstance(identity, ResolvedIdentity):
                    await self._require_result(session, identity, upload.progress, upload.parent_id)
                return UploadCompletion(node=upload.progress.node, created=False, receipt=upload.progress.receipt)
            if not isinstance(upload.progress, UploadedContent):
                raise UploadConflict()
            self._verify_checksum(upload, upload.progress)
            if max(upload.size_bytes, upload.progress.content.size) > self._max_upload_bytes:
                raise UploadTooLarge()
            result = await publish_file(
                session, identity, upload.parent_id, upload.name, upload.metadata, upload.progress.content,
            )
            await session.uploads.save(upload.model_copy(update={
                "progress": CompletedUpload(node=result, receipt=upload.progress.receipt),
            }))
            return UploadCompletion(node=result, created=True, receipt=upload.progress.receipt)
