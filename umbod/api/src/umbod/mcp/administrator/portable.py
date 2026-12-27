from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from uuid import UUID

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration.capabilities import (
    Capabilities, CapabilityManagement, PortableConfigurationCapabilities, PortableConfigurationSelection,
)
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.models import (
    AdministratorPrincipal, CapabilityPatch, CapabilityState, ConnectorDesiredState, InvocationPolicyState,
)
from umbod.core.administrator.connector_configuration.results import ConfigurationRejected
from umbod.core.administrator.models import PortableReference
from umbod.core.administrator.connectors.publication import ConnectorPublication
from umbod.core.capabilities.descriptions import CapabilityDescriptionTargetNotFoundError, ConnectorKindMismatchError
from umbod.core.connectors.portable.managed.administration import (
    ManagedPortableAdministration, PortableRuntimeConflict, PortableRuntimeStatus, PortableRuntimeUnavailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.core.invocation import ConnectorInvocationPolicyRevisionConflict
from umbod.core.publishing import PublishState
from umbod.core.responses import RetryAdvice
from umbod.mcp.tools.errors import operation_rejected

from .connector_configuration.errors import request_rejection_error
from .operation_results import PortableState
from .revisions import RevisionOperations


class PortableOperations:
    def __init__(
        self,
        access: AdministratorAccess,
        administration: Callable[[], AbstractAsyncContextManager[ManagedPortableAdministration]],
        management: Callable[[ManagedPortableAdministration], CapabilityManagement],
        revisions: RevisionOperations,
    ) -> None:
        self.revisions = revisions
        self._management = management
        self._access = access
        self._administration = administration

    @asynccontextmanager
    async def _open(
        self, principal: AdministratorPrincipal, connector: PortableReference,
    ) -> AsyncIterator[tuple[ManagedPortableAdministration, UUID]]:
        self._access.require(principal)
        try:
            async with self._administration() as administration:
                yield administration, managed_id_from_permission_id(connector.connector_id)
        except (ManagedConnectorNotFound, CapabilityDescriptionTargetNotFoundError, ConnectorKindMismatchError):
            raise operation_rejected(
                "portable_connector_not_found", "List connectors and select a current portable connector.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None
        except PortableRuntimeConflict as error:
            raise operation_rejected(
                "portable_runtime_conflict",
                f"Portable connector blocked: {error.reason}. Inspect readiness and correct the connector in Administration.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None
        except (ManagedCatalogUnavailable, PortableRuntimeUnavailable):
            raise operation_rejected(
                "portable_runtime_unavailable", "Inspect the portable connector again before retrying.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None

    async def inspect(
        self, principal: AdministratorPrincipal, connector: PortableReference,
    ) -> PortableState:
        async with self._open(principal, connector) as (administration, identifier):
            return await self._read(administration, identifier, connector)

    async def _read(
        self, administration: ManagedPortableAdministration, identifier: UUID, connector: PortableReference,
    ) -> PortableState:
        status = await administration.runtime_status(identifier)
        result = await self._management(administration).read(PortableConfigurationSelection(identifier))
        return _project(status, connector, result)

    async def update(
        self, principal: AdministratorPrincipal, connector: PortableReference, desired: ConnectorDesiredState,
    ) -> PortableState:
        if desired.is_empty():
            return await self.inspect(principal, connector)
        async with self._open(principal, connector) as (administration, identifier):
            status = await administration.runtime_status(identifier)
            patch = CapabilityPatch.model_validate({"operations": desired.operations})
            result = await self._management(administration).patch(PortableConfigurationSelection(identifier), patch)
            if isinstance(result, ConnectorInvocationPolicyRevisionConflict):
                result = CapabilityMutation.policy_rejection(result)
            if isinstance(result, ConfigurationRejected):
                raise request_rejection_error(result)
            return _project(status, connector, result)

    async def publish(
        self, principal: AdministratorPrincipal, connector: PortableReference, publication_state: PublishState,
    ) -> PortableState:
        async with self._open(principal, connector) as (administration, identifier):
            await ConnectorPublication(administration, identifier).apply(publication_state)
            return await self._read(administration, identifier, connector)


def _project(status: PortableRuntimeStatus, connector: PortableReference, result: Capabilities) -> PortableState:
    if not isinstance(result, PortableConfigurationCapabilities) or result.exposure is None:
        raise PortableRuntimeUnavailable()
    return PortableState(
        exposure=result.exposure, capability_description=result.override,
        connector=connector, publication_state="published" if status.published else "unpublished",
        ready=status.ready, can_publish=status.can_publish, can_enable=status.supported, diagnostic=status.diagnostic,
        capabilities=tuple(
            CapabilityState(
                capability_kind="tool", capability_key=tool.name, activation_status=tool.activation_status,
                invocation_policy=InvocationPolicyState(mode=tool.invocation_mode, revision=tool.policy_revision),
            )
            for tool in result.tools
        ),
    )
