from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from umbod.core.connectors.downstream_mcp.setup import (
    DownstreamSetupResult, DownstreamSetupService, PrepareDownstreamSetup,
)
from umbod.core.connectors.portable.setup import HttpSetupService, PrepareHttpSetup, SetupFailure, SetupResult

from .connector_setup_contracts import PrepareDownstreamMcp, PrepareSetupInput, ReadSetup, SetupStatusInput


type ConnectorSetupResult = SetupResult | DownstreamSetupResult


@dataclass(frozen=True)
class ConnectorSetupOperations:
    portable: HttpSetupService
    downstream: DownstreamSetupService
    portable_access: Callable[[], Awaitable[bool]]

    async def prepare(self, request: PrepareSetupInput) -> ConnectorSetupResult:
        if isinstance(request, PrepareDownstreamMcp):
            return await self.downstream.prepare(PrepareDownstreamSetup(
                endpoint_url=request.endpoint_url, display_name=request.display_name, idempotency_key=request.idempotency_key,
                capability_description=request.capability_description, tool_name_prefix=request.tool_name_prefix,
                public_path=request.public_path,
            ))
        if not await self.portable_access():
            return SetupFailure("not_found")
        return await self.portable.prepare(PrepareHttpSetup(
            connector_id=request.connector_id, expected_active_revision_id=request.expected_active_revision_id,
            target_id=request.target_id, origin=request.origin, authentication_type=request.authentication_type,
            idempotency_key=request.idempotency_key, configuration=request.configuration,
        ))

    async def status(self, request: SetupStatusInput) -> ConnectorSetupResult:
        if isinstance(request, ReadSetup):
            result = await self.downstream.status_by_id(request.setup_id)
        else:
            result = await self.downstream.status_by_key(request.idempotency_key)
        if not isinstance(result, SetupFailure) or result.code != "not_found":
            return result
        if not await self.portable_access():
            return result
        if isinstance(request, ReadSetup):
            return await self.portable.status_by_id(request.setup_id)
        return await self.portable.status_by_key(request.idempotency_key)
