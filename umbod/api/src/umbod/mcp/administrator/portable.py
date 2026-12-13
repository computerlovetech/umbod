from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Literal
from uuid import UUID

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import (
    AdministratorPrincipal, CapabilityState, InvocationPolicyState,
)
from umbod.core.administrator.models import PortableReference
from umbod.core.connectors.portable.managed.activation import set_tool_activations
from umbod.core.connectors.portable.managed.administration import (
    ManagedPortableAdministration, PortableRuntimeConflict, PortableRuntimeUnavailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.core.persistence import Database
from umbod.core.publishing import PublishState
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.mcp.tools.errors import BuiltinToolRejected

from .operation_results import PortableState


def _failure(code: str, message: str, retry: RetryAdvice) -> BuiltinToolRejected:
    return BuiltinToolRejected(
        message, details=ToolErrorDetails(code=code, message=message, issues=()), retry=retry,
    )


class PortableOperations:
    def __init__(
        self,
        access: AdministratorAccess,
        database: Database,
        administration: Callable[[], AbstractAsyncContextManager[ManagedPortableAdministration]],
    ) -> None:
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
            raise _failure(
                "portable_connector_not_found", "List connectors and select a current portable connector.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None
        except PortableRuntimeConflict as error:
            raise _failure(
                "portable_runtime_conflict",
                f"Portable connector blocked: {error.reason}. Inspect readiness and correct the connector in Administration.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None
        except (ManagedCatalogUnavailable, PortableRuntimeUnavailable):
            raise _failure(
                "portable_runtime_unavailable", "Inspect the portable connector again before retrying.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None

    async def inspect(
        self, principal: AdministratorPrincipal, connector: PortableReference,
    ) -> PortableState:
        async with self._open(principal, connector) as (administration, identifier):
            return await _state(administration, identifier, connector)

    async def activate(
        self, principal: AdministratorPrincipal, connector: PortableReference,
        changes: dict[str, Literal["enabled", "disabled"]],
    ) -> PortableState:
        async with self._open(principal, connector) as (administration, identifier):
            if changes and not await set_tool_activations(self._database, administration, identifier, changes):
                raise _failure(
                    "portable_tool_not_found", "Inspect the connector and use its exact tool capability keys.",
                    RetryAdvice.AFTER_CORRECTION,
                )
            return await _state(administration, identifier, connector)

    async def publish(
        self, principal: AdministratorPrincipal, connector: PortableReference, publication_state: PublishState,
    ) -> PortableState:
        async with self._open(principal, connector) as (administration, identifier):
            if publication_state == "published":
                await administration.publish(identifier)
            else:
                await administration.unpublish(identifier)
            return await _state(administration, identifier, connector)


async def _state(
    administration: ManagedPortableAdministration, identifier: UUID, connector: PortableReference,
) -> PortableState:
    state = await administration.runtime_state(identifier)
    return PortableState(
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
