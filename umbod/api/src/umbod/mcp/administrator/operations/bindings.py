from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.models import AdministratorModel, PortableReference
from umbod.core.connectors.portable.managed.binding_management import MissingBinding, SavedBinding
from umbod.core.connectors.portable.managed.configuration_schema import UnsupportedManagedConfiguration
from umbod.core.connectors.portable.managed.pinned_source import PinnedPortableSourceUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.setup.inspection import stable_configuration
from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.responses import RetryAdvice
from umbod.mcp.administrator.deletion_targets import TargetIdentity
from umbod.mcp.administrator.operation_results import PortableState
from umbod.mcp.administrator.services import AdministratorServices, BindingMetadata
from umbod.mcp.connector_setup_inspection import PortableSetup, portable_setup
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected


_UNAVAILABLE = (
    ManagedCatalogUnavailable, PinnedPortableSourceUnavailable, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
)
_RECOVERY = "Inspect read_connector_configuration before any further action. Never retry deletion automatically."


class TargetBinding(AdministratorModel):
    target: TargetIdentity
    binding: Annotated[MissingBinding | SavedBinding[BindingMetadata], Field(discriminator="status")]


class PortableConfigurationReport(PortableState):
    setup: PortableSetup | Literal["not_available"]
    active_revision_id: UUID
    bindings_ready: bool
    targets: tuple[TargetBinding, ...]


def _read_error(error: Exception) -> BuiltinToolRejected:
    operation_rejected_before_work()
    if isinstance(error, ManagedConnectorNotFound):
        return operation_rejected("portable_connector_not_found", "Use an exact reference from list_connectors.", RetryAdvice.AFTER_CORRECTION)
    return operation_rejected("portable_bindings_unavailable", "Could not verify target bindings. " + _RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY)


async def configuration(
    services: AdministratorServices, principal: AdministratorPrincipal, connector: PortableReference,
) -> PortableConfigurationReport:
    services.deletion.confirmation.access.require(principal)
    identifier = managed_id_from_permission_id(connector.connector_id)
    setup: PortableSetup | Literal["not_available"] = "not_available"
    try:
        async with stable_configuration(services.setup.inspector.database, identifier):
            state = await services.portable.inspect(principal, connector)
            if services.setup.access.has_author() and await services.setup.access.discoverable():
                snapshot = await services.setup.inspector.portable(identifier, services.bindings)
                report = snapshot.bindings
                setup = portable_setup(state.connector, snapshot.setup)
            else:
                report = await services.bindings.inspect(identifier)
    except (ManagedConnectorNotFound, UnsupportedManagedConfiguration, *_UNAVAILABLE) as error:
        raise _read_error(error) from None
    return PortableConfigurationReport(
        **dict(state), setup=setup, active_revision_id=report.active_revision_id, bindings_ready=report.ready,
        targets=tuple(
            TargetBinding(target=TargetIdentity(kind=ref.kind, target_id=ref.target_id), binding=binding)
            for ref, binding in report.bindings.items()
        ),
    )
