from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from umbod.core.activation import ActivationStatus
from umbod.core.administrator.access import AdministratorAccess, AdministratorAccessDenied
from umbod.core.capabilities.descriptions import CapabilityDescriptionTargetNotFoundError, ConnectorKindMismatchError
from umbod.core.capabilities.descriptions.overrides import OverrideRevisionConflictError
from umbod.core.connectors.sdk.managed.administration import (
    ManagedCapabilityChange, SdkCapabilitiesNotFound, SdkRuntimeStatus, SdkRuntimeUnavailable,
)
from umbod.core.connectors.sdk.managed.configuration_evidence import read_configuration_evidence
from umbod.core.connectors.sdk.managed.evidence import read_authored_description
from umbod.core.connectors.sdk.managed.pinned_source import (
    EffectiveSdkPin, find_verified_pin, read_managed_connector, require_pinned_read,
)
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.permissions.ports import GroupPermissionStore, PermissionChangeNotifier
from umbod.core.persistence import Database, DatabaseSession, ReadSession, TransactionMode

from .capabilities import CapabilityManagement, SdkConfigurationCapabilities, SdkConfigurationSelection
from .capability_catalog import CapabilityDeclarations, set_sdk_capabilities
from .capability_mutation import MutationFailure
from .managed_permissions import ConnectorAssignments, ExistingGroupChange, PermissionRollback, read_assignments
from .models import (
    AdministratorPrincipal, ManagedDesiredState, ManagedGroupPermissions, SetCapabilityActivation,
    SetCapabilityDescription, SetCapabilityInvocationPolicy, SetToolExposure, UseSystemCapabilityDescription,
)
from .results import ConfigurationError, ConfigurationRejected


@dataclass(frozen=True)
class ManagedConfigurationState:
    status: SdkRuntimeStatus
    capabilities: SdkConfigurationCapabilities
    group_permissions: tuple[ManagedGroupPermissions, ...]


@dataclass(frozen=True)
class _Targets:
    revision: str | EffectiveSdkPin
    assignments: ConnectorAssignments
    activations: dict[tuple[str, str], ActivationStatus]


@dataclass(frozen=True)
class _Prepared:
    selection: SdkConfigurationSelection
    desired: ManagedDesiredState
    reviewed: ManagedCapabilityChange
    targets: _Targets
    changes: tuple[ExistingGroupChange, ...]
    status: SdkRuntimeStatus


async def _configuration_revision(session: ReadSession, identifier: UUID, desired: ManagedDesiredState) -> str | EffectiveSdkPin:
    safe_controls = all(
        isinstance(op, SetToolExposure) or isinstance(op, SetCapabilityActivation) and op.activation_status == "disabled"
        for op in desired.controls
    )
    revocations = all(item.status == "disabled" for op in desired.groups for item in op.capabilities)
    if safe_controls and revocations and await read_authored_description(session, str(identifier)) is None:
        managed = await read_managed_connector(session, identifier)
        return require_pinned_read(await find_verified_pin(session, managed))
    return (await read_configuration_evidence(session, identifier)).current.revision


def _rejected(code: str, message: str) -> ConfigurationRejected:
    return ConfigurationRejected(error=ConfigurationError(code=code, message=message))


@dataclass(frozen=True)
class ManagedConfiguration:
    database: Database
    capabilities: CapabilityManagement
    permissions: GroupPermissionStore
    notifier: PermissionChangeNotifier
    access: AdministratorAccess
    current_principal: Callable[[], AdministratorPrincipal]

    async def read(self, identifier: UUID) -> ManagedConfigurationState:
        selection = SdkConfigurationSelection(identifier)
        administration = await self.capabilities.sdk()
        status = await administration.runtime_status(identifier)
        declarations = await self.capabilities.catalog.declarations(selection.kind, selection.connector_id, selection.include)
        async with self.database.read_session() as session:
            return await self._state(session, selection, declarations, status)

    async def _state(
        self, session: ReadSession, selection: SdkConfigurationSelection,
        declarations: CapabilityDeclarations, status: SdkRuntimeStatus,
    ) -> ManagedConfigurationState:
        result = await self.capabilities.result_in_session(session, selection, declarations)
        if not isinstance(result, SdkConfigurationCapabilities):
            raise SdkRuntimeUnavailable()
        assignments = await read_assignments(session, selection.key.connector_id)
        return ManagedConfigurationState(status, result, assignments.project(declarations.identities))

    async def _targets(
        self, session: ReadSession, selection: SdkConfigurationSelection, desired: ManagedDesiredState,
    ) -> _Targets:
        identifier = selection.key.connector_id
        assignments = await read_assignments(session, identifier)
        reader = self.capabilities.catalog.in_session(session).activations
        operations = tuple(op for op in desired.controls if isinstance(op, SetCapabilityActivation))
        statuses = {
            kind: await reader.get_connector_statuses("sdk", identifier, kind)
            for kind in {op.capability_kind for op in operations}
        }
        revision = await _configuration_revision(session, UUID(selection.connector_id), desired)
        return _Targets(revision, assignments.targets(desired), {
            (op.capability_kind, op.capability_key): statuses[op.capability_kind].get(op.capability_key, ActivationStatus.DISABLED)
            for op in operations
        })

    async def update(
        self, identifier: UUID, desired: ManagedDesiredState,
    ) -> ManagedConfigurationState | MutationFailure:
        self.access.require(self.current_principal())
        if not desired.operations:
            return await self.read(identifier)
        selection = SdkConfigurationSelection(identifier)
        async with self.database.read_session() as session:
            targets = await self._targets(session, selection, desired)
        prepared = await self._prepare(selection, desired, targets)
        if isinstance(prepared, ConfigurationRejected):
            return prepared
        return await self._write(prepared)

    async def _write(self, prepared: _Prepared) -> ManagedConfigurationState | MutationFailure:
        try:
            async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                self.access.require(self.current_principal())
                result = await self._commit(session, prepared)
        except PermissionRollback as failure:
            return _rejected(failure.failure.value, "Group assignment changed")
        except OverrideRevisionConflictError:
            return self.capabilities.mutation.concurrent_description_change()
        except (
            AdministratorAccessDenied, ManagedConnectorNotFound, ManagedCatalogUnavailable,
            ConnectorKindMismatchError, CapabilityDescriptionTargetNotFoundError,
        ):
            raise
        except Exception:
            raise SdkRuntimeUnavailable() from None
        if not isinstance(result, tuple):
            return result
        state, changed = result
        if changed:
            self.notifier.permissions_changed()
        return state

    async def _prepare(
        self, selection: SdkConfigurationSelection, desired: ManagedDesiredState,
        targets: _Targets,
    ) -> _Prepared | ConfigurationRejected:
        identifier = UUID(selection.connector_id)
        administration = await self.capabilities.sdk()
        status = await administration.runtime_status(identifier)
        controls = tuple(
            op for op in desired.controls if isinstance(op, (SetCapabilityActivation, SetCapabilityInvocationPolicy))
        )
        candidate = await self.capabilities.validate_sdk(identifier, controls)
        requested = {
            (cap.capability_kind, cap.capability_key) for op in desired.groups for cap in op.capabilities
        }
        if isinstance(candidate, SdkCapabilitiesNotFound) or requested - candidate.inventory.capabilities.identities:
            return _rejected("capability_not_found", "Connector capability not found")
        if any(isinstance(op, (SetCapabilityDescription, UseSystemCapabilityDescription)) for op in desired.controls):
            await self.capabilities.catalog.sdk_description(identifier)
        changes = []
        for operation in desired.groups:
            change = await ExistingGroupChange.prepare(self.permissions, selection.key.connector_id, operation)
            if targets.assignments.groups.get(operation.group_id) != change.group:
                return _rejected("group_instance_changed", "Group registration changed")
            changes.append(change)
        return _Prepared(selection, desired, candidate, targets, tuple(changes), status)

    async def _commit(
        self, session: DatabaseSession, command: _Prepared,
    ) -> tuple[ManagedConfigurationState, bool] | MutationFailure:
        selection = command.selection
        current = await self._targets(session, selection, command.desired)
        if current != command.targets:
            return _rejected("revision_conflict", "Connector configuration changed")
        failure = await self.capabilities.mutation.apply_in_session(
            session, selection.key, command.desired.controls, command.reviewed, publish_tool_events=True,
        )
        if failure is not None:
            return failure
        changed = False
        for change in command.changes:
            changed |= await change.apply(session, self.permissions)
        declarations = CapabilityDeclarations()
        set_sdk_capabilities(declarations, command.reviewed.inventory)
        state = await self._state(session, selection, declarations, command.status)
        self.access.require(self.current_principal())
        return state, changed
