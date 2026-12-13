from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from umbod.core.connectors.downstream_mcp.setup import (
    DownstreamSetupResult, DownstreamSetupService, PrepareDownstreamSetup,
)
from umbod.core.connectors.native.setup import NativePending, NativeReady, NativeSetupService
from umbod.core.connectors.portable.setup import HttpSetupService, HttpTargetProposal, PrepareHttpSetup, SetupFailure, SetupResult
from umbod.core.identity.portable import managed_id_from_permission_id

from .connector_setup_contracts import ConfigureDownstreamMcp, ConfigureNative, PrepareDownstreamMcp, PrepareSetupInput, ReadSetup, SetupStatusInput


type ConnectorSetupResult = SetupResult | DownstreamSetupResult | NativePending | NativeReady


@dataclass(frozen=True)
class ConnectorSetupOperations:
    native: NativeSetupService
    portable: HttpSetupService
    downstream: DownstreamSetupService
    portable_access: Callable[[], Awaitable[bool]]

    async def prepare(self, request: PrepareSetupInput) -> ConnectorSetupResult:
        if isinstance(request, ConfigureNative):
            return await self.native.prepare(
                request.connector.connector_id, request.expected_revision, request.configuration.settings, request.idempotency_key,
            )
        if isinstance(request, (PrepareDownstreamMcp, ConfigureDownstreamMcp)):
            configuration = request.configuration
            return await self.downstream.prepare(PrepareDownstreamSetup(
                endpoint_url=configuration.endpoint_url, display_name=configuration.display_name, idempotency_key=request.idempotency_key,
                capability_description=configuration.capability_description, tool_name_prefix=configuration.tool_name_prefix,
                public_path=configuration.public_path, authentication=configuration.authentication,
                credential_action=request.configuration.credential_action if isinstance(request, ConfigureDownstreamMcp) else "preserve",
                connector_id=request.connector.connector_id if isinstance(request, ConfigureDownstreamMcp) else "",
                expected_revision=request.expected_revision if isinstance(request, ConfigureDownstreamMcp) else "",
            ))
        if not await self.portable_access():
            return SetupFailure("not_found")
        return await self.portable.prepare(PrepareHttpSetup(
            connector_id=managed_id_from_permission_id(request.connector.connector_id), expected_active_revision_id=request.expected_revision,
            http_targets=tuple(
                HttpTargetProposal(
                    target_id=target.target_id, origin=target.origin,
                    authentication_type=target.authentication_type, action=target.action,
                )
                for target in request.configuration.http_targets
            ),
            idempotency_key=request.idempotency_key, configuration=request.configuration.settings,
        ))

    async def status(self, request: SetupStatusInput) -> ConnectorSetupResult:
        for service in (self.downstream, self.native):
            if isinstance(request, ReadSetup):
                result = await service.status_by_id(request.setup_id)
            else:
                result = await service.status_by_key(request.idempotency_key)
            if not isinstance(result, SetupFailure) or result.code != "not_found":
                return result
        if not await self.portable_access():
            return SetupFailure("not_found")
        if isinstance(request, ReadSetup):
            return await self.portable.receipt_by_id(request.setup_id)
        return await self.portable.status_by_key(request.idempotency_key)
