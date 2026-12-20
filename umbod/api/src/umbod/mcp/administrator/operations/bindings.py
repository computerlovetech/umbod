import json
from typing import Annotated, Literal
from uuid import UUID

from mcp.types import InputRequiredResult
from pydantic import Field
from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.models import AdministratorModel, PortableReference
from umbod.core.connectors.portable.managed.binding_management import BindingSelection, MissingBinding, Removal, SavedBinding
from umbod.core.connectors.portable.managed.pinned_source import PinnedPortableSourceUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.setup.inspection import stable_configuration
from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.responses import RetryAdvice
from umbod.core.connectors.portable.managed.configuration_schema import UnsupportedManagedConfiguration
from umbod.mcp.connector_setup_inspection import PortableSetup, portable_setup
from umbod.mcp.administrator.operation_results import PortableState
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change
from umbod.mcp.administrator.confirmation import CONFIRMATION_UNAVAILABLE_WITH_UI
from umbod.mcp.administrator.services import AdministratorServices, BindingMetadata
from umbod.mcp.elicitation import ConfirmationOperation
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected


_CONFIRMATION = ConfirmationOperation(
    tool_name="admin_apply", purpose="admin_delete_portable_target_binding:v1",
    request_key="admin_delete_portable_target_binding_approval", nonce_prefix="admin-delete-portable-target-binding",
)
_UNAVAILABLE = (
    ManagedCatalogUnavailable, PinnedPortableSourceUnavailable, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
)
_RECOVERY = "Inspect read_connector_configuration before any further action. Never retry deletion automatically."


class TargetIdentity(AdministratorModel):
    kind: TargetKindId = Field(min_length=1, description="Exact target kind from read_connector_configuration.")
    target_id: str = Field(min_length=1, description="Exact target ID within that kind.")


class BindingRemoval(AdministratorModel):
    target: TargetIdentity
    expected_active_revision_id: UUID = Field(description="active_revision_id from the same inspection.")
    expected_binding_version: UUID = Field(description="Saved binding version for this target from the same inspection.")


class DeleteBinding(OperationInput):
    operation: Literal["update_connector_configuration"]
    connector: PortableReference = Field(description="Exact portable reference from read_connector_configuration.")
    delete_portable_target_binding: BindingRemoval


class TargetBinding(AdministratorModel):
    target: TargetIdentity
    binding: Annotated[MissingBinding | SavedBinding[BindingMetadata], Field(discriminator="status")]


class PortableConfigurationReport(PortableState):
    setup: PortableSetup | Literal["not_available"]
    active_revision_id: UUID
    bindings_ready: bool
    targets: tuple[TargetBinding, ...]


class DeletedBinding(AdministratorModel):
    connector: PortableReference
    target: TargetIdentity
    deleted: Literal[True]


def _read_error(error: Exception) -> BuiltinToolRejected:
    operation_rejected_before_work()
    if isinstance(error, ManagedConnectorNotFound):
        return operation_rejected("portable_connector_not_found", "Use an exact reference from list_connectors.", RetryAdvice.AFTER_CORRECTION)
    return operation_rejected("portable_bindings_unavailable", "Could not verify target bindings. " + _RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY)


def _changed() -> BuiltinToolRejected:
    operation_rejected_before_work()
    return operation_rejected(
        "portable_binding_changed", "Binding missing or changed. Inspect read_connector_configuration and request fresh approval.",
        RetryAdvice.AFTER_CORRECTION,
    )


async def configuration(
    services: AdministratorServices, principal: AdministratorPrincipal, connector: PortableReference,
) -> PortableConfigurationReport:
    services.confirmation.access.require(principal)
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


async def delete(
    services: AdministratorServices, principal: AdministratorPrincipal, request: DeleteBinding,
) -> DeletedBinding | InputRequiredResult:
    services.confirmation.access.require(principal)
    operation_rejected_before_work()
    removal = request.delete_portable_target_binding
    selection = BindingSelection(
        managed_id_from_permission_id(request.connector.connector_id), removal.expected_active_revision_id,
        TargetRef(removal.target.kind, removal.target.target_id), removal.expected_binding_version,
    )
    try:
        consequence = await services.bindings.prepare(selection)
    except (ManagedConnectorNotFound, *_UNAVAILABLE) as error:
        raise _read_error(error) from None
    if isinstance(consequence, Removal):
        raise _changed()
    prompt = (
        f"Permanently remove the saved binding for target {json.dumps(removal.target.target_id)} of kind {json.dumps(removal.target.kind)} "
        f"from connector {request.connector.connector_id} (revision {selection.active_revision_id}, binding {selection.version})? "
        f"{consequence} The connector will not be ready until this target is configured again. Other bindings are preserved."
    )
    decision = await services.confirmation.require(
        principal, request, operation=_CONFIRMATION, prompt=prompt, error_prefix="portable_binding_deletion",
        denial="Binding deletion requires fresh human approval. The binding was not deleted.",
        unavailable=CONFIRMATION_UNAVAILABLE_WITH_UI,
    )
    if isinstance(decision, InputRequiredResult):
        return decision
    try:
        result = await services.bindings.delete(selection)
    except ManagedConnectorNotFound:
        raise _changed() from None
    except _UNAVAILABLE:
        result = Removal.UNCONFIRMED
    if result is Removal.CHANGED:
        raise _changed()
    if result is not Removal.DELETED:
        raise operation_rejected("portable_binding_deletion_unconfirmed", _RECOVERY, RetryAdvice.INSPECT_BEFORE_RETRY)
    return DeletedBinding(connector=request.connector, target=removal.target, deleted=True)


DELETE = change(
    delete, "Use connector and delete_portable_target_binding to permanently remove one saved binding, not its declaration. "
    "Copy the exact connector, target, revision and version from read_connector_configuration. "
    "Requires direct human confirmation. Use Administration if unavailable.",
    interaction=Interaction.CONFIRM, recovery=_RECOVERY,
)
