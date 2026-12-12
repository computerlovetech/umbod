from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from umbod.core.connectors.portable.setup import PrepareHttpSetup, SetupResult

from .connector_setup_contracts import PrepareSetupInput, ReadSetup, RecoverSetup, SetupStatusInput


@dataclass(frozen=True)
class ConnectorSetupOperations:
    prepare_portable_http: Callable[[PrepareHttpSetup], Awaitable[SetupResult]]
    read_setup: Callable[[UUID], Awaitable[SetupResult]]
    recover_setup: Callable[[UUID], Awaitable[SetupResult]]

    async def prepare(self, request: PrepareSetupInput) -> SetupResult:
        return await self.prepare_portable_http(PrepareHttpSetup(
            connector_id=request.connector_id, expected_active_revision_id=request.expected_active_revision_id,
            target_id=request.target_id, origin=request.origin, authentication_type=request.authentication_type,
            idempotency_key=request.idempotency_key,
        ))

    async def status(self, request: SetupStatusInput) -> SetupResult:
        match request:
            case ReadSetup():
                return await self.read_setup(request.setup_id)
            case RecoverSetup():
                return await self.recover_setup(request.idempotency_key)
