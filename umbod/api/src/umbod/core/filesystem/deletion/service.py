from ..authorization import FilesystemIdentityResolver, PermissionDenied
from ..authorization.managed import FilesystemCaller, FilesystemIdentity, authorized_identity
from ..authorization.service import resolved_permissions
from ..errors import WrongNodeKind
from ..models import NodeId, NodeKind, Permission
from ..transactions import FilesystemReadSession, FilesystemSession, FilesystemTransactions


async def _require_file(
    session: FilesystemReadSession | FilesystemSession, identity: FilesystemIdentity, node_id: NodeId,
) -> None:
    permissions = await resolved_permissions(identity, node_id, session.namespace, session.access_control)
    if not {Permission.DISCOVER, Permission.DELETE} <= permissions:
        raise PermissionDenied()
    node = await session.namespace.get_node(node_id)
    if node.kind != NodeKind.FILE:
        raise WrongNodeKind(str(node_id))


class DeletionService:
    def __init__(
        self, resolver: FilesystemIdentityResolver, transactions: FilesystemTransactions,
    ) -> None:
        self._resolver = resolver
        self._transactions = transactions

    async def check_delete_eligibility(self, snapshot: FilesystemCaller, node_id: NodeId) -> None:
        async with (
            self._transactions.read() as session,
            authorized_identity(self._resolver, snapshot, session.access_control) as identity,
        ):
            await _require_file(session, identity, node_id)

    async def delete_file(
        self, snapshot: FilesystemCaller, node_id: NodeId, *, expected_revision: int,
    ) -> None:
        async with (
            self._transactions.transaction() as session,
            authorized_identity(self._resolver, snapshot, session.access_control) as identity,
        ):
            await _require_file(session, identity, node_id)
            await session.namespace.delete_node(node_id, expected_revision=expected_revision)
            await session.access_control.clear_node(node_id)
