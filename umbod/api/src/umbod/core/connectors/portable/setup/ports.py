from typing import Protocol
from uuid import UUID

from umbod.core.persistence import DatabaseSession, ReadSession

from ..managed.http_authentication import PortableHttpAuthentication, PortableHttpAuthenticationSnapshot
from ..managed.models import ManagedHttpTargetDeclaration
from ..managed.schema import ManagedHttpTargetKey


class SetupBindings(Protocol):
    async def read_in_session(
        self, session: ReadSession, connector_id: UUID,
    ) -> PortableHttpAuthenticationSnapshot: ...

    async def save_in_session(
        self, session: DatabaseSession, target: ManagedHttpTargetKey, authentication: PortableHttpAuthentication, declaration: ManagedHttpTargetDeclaration,
    ) -> UUID: ...
