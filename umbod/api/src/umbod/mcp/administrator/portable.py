from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from uuid import UUID

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import (
    AdministratorPrincipal, CapabilityState, ConnectorDesiredState, InvocationPolicyState,
    SetCapabilityActivation, SetToolExposure,
)
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation, exposure_key
from umbod.core.administrator.connector_configuration.results import ConfigurationRejected
from umbod.core.administrator.models import PortableReference
from umbod.core.administrator.publication import ConnectorPublication
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.connectors.portable.managed.activation import set_tool_activations
from umbod.core.connectors.portable.managed.administration import (
    ManagedPortableAdministration, PortableRuntimeConflict, PortableRuntimeUnavailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.core.persistence import Database
from umbod.core.publishing import PublishState
from umbod.core.responses import RetryAdvice
from umbod.core.system_settings.ports import ExposureReader
from umbod.mcp.tools.errors import operation_rejected

from .connector_configuration.errors import configuration_rejection_error
from .operation_results import PortableState
from .revisions import RevisionOperations


class PortableOperations:
    def __init__(
        self,
        access: AdministratorAccess,
        database: Database,
        administration: Callable[[], AbstractAsyncContextManager[ManagedPortableAdministration]],
        mutation: CapabilityMutation,
        exposure: ExposureReader,
        revisions: RevisionOperations,
    ) -> None:
        self.revisions = revisions
        self._mutation = mutation
        self._exposure = exposure
        self._access = access
        self._database = database
        self._administration = administration

    @asynccontextmanager
    async def _open(
        self, principal: AdministratorPrincipal, connector: PortableReference,
    ) -> AsyncIterator[tuple[ManagedPortableAdministration, UUID]]:
        self._access.require(principal)
        try:
            async with self._administration() as administration:
                yield administration, managed_id_from_permission_id(connector.connector_id)
        except ManagedConnectorNotFound:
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
            return await _state(administration, identifier, connector, self._exposure)

    async def update(
        self, principal: AdministratorPrincipal, connector: PortableReference, desired: ConnectorDesiredState,
    ) -> PortableState:
        async with self._open(principal, connector) as (administration, identifier):
            if len(desired.operations) == 1 and isinstance(desired.operations[0], SetToolExposure):
                result = await self._mutation.apply(_key(connector), (desired.operations[0],), publish_tool_events=True)
                if isinstance(result, ConfigurationRejected):
                    raise configuration_rejection_error(result)
                if result is not None:
                    raise PortableRuntimeUnavailable()
                return await _state(administration, identifier, connector, self._exposure)
            changes = {
                item.capability_key: item.activation_status for item in desired.operations
                if isinstance(item, SetCapabilityActivation) and item.capability_kind == "tool"
            }
            if len(changes) != len(desired.operations) or (
                changes and not await set_tool_activations(self._database, administration, identifier, changes)
            ):
                raise operation_rejected(
                    "portable_tool_not_found", "Inspect the connector and use its exact tool capability keys.",
                    RetryAdvice.AFTER_CORRECTION,
                )
            return await _state(administration, identifier, connector, self._exposure)

    async def publish(
        self, principal: AdministratorPrincipal, connector: PortableReference, publication_state: PublishState,
    ) -> PortableState:
        async with self._open(principal, connector) as (administration, identifier):
            await ConnectorPublication(administration, identifier).apply(publication_state)
            return await _state(administration, identifier, connector, self._exposure)


def _key(connector: PortableReference) -> ConnectorCapabilityDescriptionKey:
    return ConnectorCapabilityDescriptionKey(kind="portable", connector_id=connector.connector_id)


async def _state(
    administration: ManagedPortableAdministration, identifier: UUID, connector: PortableReference, exposure: ExposureReader,
) -> PortableState:
    state = await administration.runtime_state(identifier)
    return PortableState(
        exposure=await exposure.get(exposure_key(_key(connector))),
        connector=connector, publication_state="published" if state.published else "unpublished",
        ready=state.ready, can_publish=state.can_publish, can_enable=state.supported, diagnostic=state.diagnostic,
        capabilities=tuple(
            CapabilityState(
                capability_kind="tool", capability_key=tool.operation_name,
                activation_status="enabled" if tool.enabled else "disabled",
                invocation_policy=InvocationPolicyState(mode=tool.invocation_mode, revision=tool.policy_revision),
            )
            for tool in state.tools
        ),
    )
