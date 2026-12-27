from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.models import AdministratorModel, SdkReference
from umbod.core.connectors.sdk.installed.models import InstalledOrigin, InstalledOriginUnavailable
from umbod.core.connectors.sdk.installed.queries import connector_origin
from umbod.core.connectors.sdk.managed.binding_management import MissingBinding, SavedBinding
from umbod.core.connectors.sdk.managed.configuration_schema import UnsupportedManagedConfiguration
from umbod.core.connectors.sdk.managed.pinned_source import EffectiveSdkPin, PinnedSdkSourceUnavailable
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.sdk.setup.inspection import stable_configuration
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.responses import RetryAdvice
from umbod.mcp.administrator.deletion_targets import TargetIdentity
from umbod.mcp.administrator.operation_results import SdkState
from umbod.mcp.administrator.services import AdministratorServices, BindingMetadata
from umbod.mcp.connector_setup_inspection import SdkSetup, sdk_setup
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected


_UNAVAILABLE = (
    InstalledOriginUnavailable, ManagedCatalogUnavailable, PinnedSdkSourceUnavailable, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
)
_RECOVERY = "Inspect read_connector_configuration before any further action. Never retry deletion automatically."


class TargetBinding(AdministratorModel):
    target: TargetIdentity
    binding: Annotated[MissingBinding | SavedBinding[BindingMetadata], Field(discriminator="status")]


class SdkConfigurationReport(SdkState):
    setup: SdkSetup | Literal["not_available"]
    active_revision_id: UUID
    bindings_ready: bool
    targets: tuple[TargetBinding, ...]


def _read_error(error: Exception) -> BuiltinToolRejected:
    operation_rejected_before_work()
    if isinstance(error, ManagedConnectorNotFound):
        return operation_rejected("sdk_connector_not_found", "Use an exact reference from list_connectors.", RetryAdvice.AFTER_CORRECTION)
    return operation_rejected("sdk_bindings_unavailable", "Could not verify target bindings. " + _RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY)


async def _setup_visible(services: AdministratorServices, connector_id: UUID) -> bool:
    access = services.setup.access
    if not access.has_author():
        return False
    async with services.setup.inspector.database.read_session() as session:
        origin = await connector_origin(session, connector_id)
    if isinstance(origin, InstalledOrigin):
        return origin.selected
    return await access.discoverable()


async def configuration(
    services: AdministratorServices, principal: AdministratorPrincipal, connector: SdkReference,
) -> SdkConfigurationReport:
    services.deletion.confirmation.access.require(principal)
    identifier = managed_id_from_permission_id(connector.connector_id)
    setup: SdkSetup | Literal["not_available"] = "not_available"
    try:
        async with stable_configuration(services.setup.inspector.database, identifier) as evidence:
            state = await services.sdk.inspect(principal, connector)
            if isinstance(evidence, EffectiveSdkPin):
                if state.diagnostic != "unsupported_inventory":
                    raise ManagedCatalogUnavailable()
                return SdkConfigurationReport(
                    **dict(state), setup="not_available", active_revision_id=evidence.revision.revision_id,
                    bindings_ready=False, targets=(),
                )
            if await _setup_visible(services, identifier):
                snapshot = await services.setup.inspector.sdk(identifier, services.bindings)
                report = snapshot.bindings
                setup = sdk_setup(state.connector, snapshot.setup)
            else:
                report = await services.bindings.inspect(identifier)
    except (ManagedConnectorNotFound, UnsupportedManagedConfiguration, *_UNAVAILABLE) as error:
        raise _read_error(error) from None
    return SdkConfigurationReport(
        **dict(state), setup=setup, active_revision_id=report.active_revision_id, bindings_ready=report.ready,
        targets=tuple(
            TargetBinding(target=TargetIdentity(kind=ref.kind, target_id=ref.target_id), binding=binding)
            for ref, binding in report.bindings.items()
        ),
    )
