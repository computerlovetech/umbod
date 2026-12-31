from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from uuid import UUID

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration.managed import ManagedConfiguration, ManagedConfigurationState
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.models import (
    AdministratorPrincipal, CapabilityState, ConnectorDesiredState, InvocationPolicyState,
)
from umbod.core.administrator.connector_configuration.results import ConfigurationRejected
from umbod.core.administrator.models import SdkReference
from umbod.core.administrator.connectors.publication import ConnectorPublication
from umbod.core.capabilities.descriptions import CapabilityDescriptionTargetNotFoundError, ConnectorKindMismatchError
from umbod.core.connectors.sdk.managed.administration import (
    ManagedSdkAdministration, SdkRuntimeConflict, SdkRuntimeUnavailable,
)
from umbod.core.connectors.sdk.managed.pinned_source import PinnedSdkSourceUnavailable
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.invocation import ConnectorInvocationPolicyRevisionConflict
from umbod.core.publishing import PublishState
from umbod.core.responses import RetryAdvice
from umbod.mcp.tools.errors import operation_rejected

from .connector_configuration.errors import request_rejection_error
from .operation_results import SdkState
from .revisions import RevisionOperations


class SdkOperations:
    def __init__(
        self,
        access: AdministratorAccess,
        administration: Callable[[], AbstractAsyncContextManager[ManagedSdkAdministration]],
        management: Callable[[ManagedSdkAdministration], ManagedConfiguration],
        revisions: RevisionOperations,
    ) -> None:
        self.revisions = revisions
        self._management = management
        self._access = access
        self._administration = administration

    @asynccontextmanager
    async def _open(
        self, principal: AdministratorPrincipal, connector: SdkReference,
    ) -> AsyncIterator[tuple[ManagedSdkAdministration, UUID]]:
        self._access.require(principal)
        try:
            async with self._administration() as administration:
                yield administration, managed_id_from_permission_id(connector.connector_id)
        except (ManagedConnectorNotFound, CapabilityDescriptionTargetNotFoundError, ConnectorKindMismatchError):
            raise operation_rejected(
                "sdk_connector_not_found", "List connectors and select a current SDK connector.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None
        except SdkRuntimeConflict as error:
            raise operation_rejected(
                "sdk_runtime_conflict",
                f"SDK connector blocked: {error.reason}. Inspect readiness and correct the connector in Administration.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None
        except (ManagedCatalogUnavailable, PinnedSdkSourceUnavailable, SdkRuntimeUnavailable):
            raise operation_rejected(
                "sdk_runtime_unavailable", "Inspect the SDK connector again before retrying.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None

    async def inspect(
        self, principal: AdministratorPrincipal, connector: SdkReference,
    ) -> SdkState:
        async with self._open(principal, connector) as (administration, identifier):
            return await self._read(administration, identifier, connector)

    async def _read(
        self, administration: ManagedSdkAdministration, identifier: UUID, connector: SdkReference,
    ) -> SdkState:
        return _project(connector, await self._management(administration).read(identifier))

    async def update(
        self, principal: AdministratorPrincipal, connector: SdkReference, desired: ConnectorDesiredState,
    ) -> SdkState:
        async with self._open(principal, connector) as (administration, identifier):
            result = await self._management(administration).update(identifier, desired)
            if isinstance(result, ConnectorInvocationPolicyRevisionConflict):
                result = CapabilityMutation.policy_rejection(result)
            if isinstance(result, ConfigurationRejected):
                raise request_rejection_error(result)
            return _project(connector, result)

    async def publish(
        self, principal: AdministratorPrincipal, connector: SdkReference, publication_state: PublishState,
    ) -> SdkState:
        async with self._open(principal, connector) as (administration, identifier):
            await ConnectorPublication(administration, identifier).apply(publication_state)
            return await self._read(administration, identifier, connector)


def _project(connector: SdkReference, state: ManagedConfigurationState) -> SdkState:
    status = state.status
    result = state.capabilities
    if result.exposure is None:
        raise SdkRuntimeUnavailable()
    return SdkState(
        group_permissions=state.group_permissions,
        exposure=result.exposure, direct_only=result.direct_only, capability_description=result.override,
        connector=connector, publication_state="published" if status.published else "unpublished",
        ready=status.ready, can_publish=status.can_publish, can_enable=status.supported, diagnostic=status.diagnostic,
        capabilities=tuple(
            CapabilityState(
                capability_kind="tool", capability_key=tool.name, activation_status=tool.activation_status,
                invocation_policy=InvocationPolicyState(mode=tool.invocation_mode, revision=tool.policy_revision),
            )
            for tool in result.tools
        ) + tuple(
            CapabilityState(
                capability_kind="prompt", capability_key=prompt.name, activation_status=prompt.activation_status,
            )
            for prompt in result.prompts
        ) + tuple(
            CapabilityState(
                capability_kind=resource.kind, capability_key=resource.uri, activation_status=resource.activation_status,
            )
            for resource in result.resources
        ),
    )
