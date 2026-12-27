from collections.abc import Awaitable, Callable
from typing import Literal, Protocol

from pydantic import TypeAdapter

from umbod.core.activation import (
    ActivationStatus,
    CapabilityActivationState,
    CapabilityRef,
)
from umbod.core.activation.stores.service import (
    set_statuses_in_session,
)
from umbod.core.administrator.connector_configuration import (
    ConfigurationConflict,
    ConfigurationError,
    ConfigurationRejected,
    SetCapabilityActivation,
    SetCapabilityDescription,
    SetCapabilityInvocationPolicy,
    UseSystemCapabilityDescription,
)
from umbod.core.capabilities.descriptions.overrides import (
    CapabilityDescriptionOverrideState,
    ConnectorCapabilityDescriptionKey,
    OverriddenCapabilityDescription,
    OverrideRevisionConflictError,
    SystemCapabilityDescription,
)
from umbod.core.connectors.downstream_mcp.stores.ports import CONNECTOR_DEFINITION_ADAPTER
from umbod.core.connectors.downstream_mcp.stores.queries import query_all
from umbod.core.connectors.downstream_mcp.stores.schema import CONNECTOR_DEFINITION_CONNECTOR_ID, CONNECTOR_DEFINITION_TABLE
from umbod.core.connectors.sdk.managed.administration import ManagedCapabilityChange
from umbod.core.connectors.sdk.managed.catalog_models import ManagedInventoryAvailable
from umbod.core.connectors.sdk.managed.configuration_evidence import read_configuration_evidence
from umbod.core.connectors.sdk.managed.evidence import read_inventory
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.connectors.sdk.managed.pinned_source import (
    require_managed_permission_target,
)
from umbod.core.invocation import (
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyRevisionConflict,
    ConnectorInvocationPolicyUpdate,
    compare_and_set_invocation_policies,
)
from umbod.core.invocation.events import connector_invocation_policy_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import Database, DatabaseSession, Equals, ReadSession, TransactionMode
from umbod.core.system_settings.provider_exposure import (
    ExposureRejection, prepare_exposure, read_exposure_state, save_exposure_state,
)
from umbod.core.tool_exposure import ExposureDefaults, ExposureState, ProviderKey

from .models import CapabilityOperation, PatchOperation, SetToolExposure, has_duplicate_targets


_PROVIDER_KEY = TypeAdapter(ProviderKey)


def exposure_key(key: ConnectorCapabilityDescriptionKey) -> str:
    return f"connector:{key.connector_id}"


def validate_direct_tools(
    required: bool, exposures: tuple[SetToolExposure, ...],
) -> ConfigurationRejected | None:
    if required and any(not op.policy.direct_only for op in exposures):
        return ConfigurationRejected(error=ConfigurationError(
            code="direct_tools_required", message="UploadedFile tools require Direct mode",
        ))
    return None


async def _prepare_exposure(
    session: DatabaseSession, key: ConnectorCapabilityDescriptionKey, operations: tuple[SetToolExposure, ...],
    defaults: ExposureDefaults, direct_only: bool,
) -> ExposureState | ConfigurationRejected | None:
    if not operations:
        return None
    if key.kind == "downstream_mcp":
        row = await session.find_one(
            CONNECTOR_DEFINITION_TABLE, query_all(Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, key.connector_id)),
        )
        if row is None:
            return ConfigurationRejected(error=ConfigurationError(
                code="capability_not_found", message="Downstream connector not found",
            ))
    provider = exposure_key(key)
    if not _PROVIDER_KEY.validator.isinstance_python(provider):
        return ConfigurationRejected(error=ConfigurationError(
            code="invalid_provider_key", message="Connector ID cannot identify a tool provider",
        ))
    desired = operations[0]
    mode = "direct" if direct_only else defaults.for_key(provider)
    result = await prepare_exposure(session, provider, desired.expected_revision, desired.policy, mode)
    if isinstance(result, ExposureRejection):
        return ConfigurationRejected(error=ConfigurationError(code=result.code, message=result.message))
    return result


async def _current_sdk_change(
    session: DatabaseSession, key: ConnectorCapabilityDescriptionKey, change: ManagedCapabilityChange,
) -> bool:
    connector_id = managed_id_from_permission_id(key.connector_id)
    current = await read_inventory(session, str(connector_id))
    if not isinstance(current, ManagedInventoryAvailable) or not current.capabilities.matches(change.inventory.capabilities):
        return False
    if change.expected == "inventory_only":
        return True
    evidence = await read_configuration_evidence(session, connector_id)
    return evidence.current.revision == change.expected.revision


class DescriptionSessionMutation(Protocol):
    async def get_in_session(
        self, session: DatabaseSession, key: ConnectorCapabilityDescriptionKey
    ) -> CapabilityDescriptionOverrideState: ...

    async def compare_and_swap_in_session(
        self,
        session: DatabaseSession,
        key: ConnectorCapabilityDescriptionKey,
        state: str,
        description: str,
        expected_revision: int,
    ) -> int: ...


type MutationFailure = ConfigurationRejected | ConnectorInvocationPolicyRevisionConflict


class CapabilityMutation:
    def __init__(
        self, database: Database, descriptions: DescriptionSessionMutation, defaults: ExposureDefaults,
    ) -> None:
        self._database = database
        self._descriptions = descriptions
        self._defaults = defaults

    async def read_exposure(self, session: ReadSession, key: str) -> ExposureState:
        return await read_exposure_state(session, key, self._defaults.for_key(key))

    @staticmethod
    def policy_rejection(result: ConnectorInvocationPolicyRevisionConflict) -> ConfigurationRejected:
        conflicts = tuple(
            ConfigurationConflict(
                target=f"tool/{conflict.key.operation_name}/invocation_policy",
                expected_revision=conflict.expected_revision,
                current_revision=conflict.current_revision,
            )
            for conflict in result.conflicts
        )
        return CapabilityMutation.revision_rejection("Invocation policy", conflicts)

    async def apply_and_read[T](
        self, key: ConnectorCapabilityDescriptionKey, operations: tuple[PatchOperation, ...],
        read: Callable[[DatabaseSession], Awaitable[T]], reviewed: ManagedCapabilityChange | Literal["not_required"],
        *, publish_tool_events: bool,
    ) -> T | MutationFailure:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                failure = await self.apply_in_session(
                    session, key, operations, reviewed, publish_tool_events=publish_tool_events,
                )
                if failure is not None:
                    return failure
                return await read(session)
        except OverrideRevisionConflictError:
            return self.concurrent_description_change()

    @staticmethod
    def concurrent_description_change() -> ConfigurationRejected:
        return ConfigurationRejected(error=ConfigurationError(
            code="revision_conflict", message="Capability description changed concurrently",
        ))

    async def apply_in_session(
        self, session: DatabaseSession, key: ConnectorCapabilityDescriptionKey,
        operations: tuple[PatchOperation, ...], reviewed: ManagedCapabilityChange | Literal["not_required"],
        *, publish_tool_events: bool,
    ) -> MutationFailure | None:
        if has_duplicate_targets(operations):
            return ConfigurationRejected(error=ConfigurationError(
                code="duplicate_target", message="Desired state contains duplicate configuration targets",
            ))
        exposures = tuple(op for op in operations if isinstance(op, SetToolExposure))
        direct_only = False
        if key.kind == "sdk" and (isinstance(reviewed, ManagedCapabilityChange) or any(
            isinstance(op, (SetCapabilityActivation, SetCapabilityInvocationPolicy, SetToolExposure)) for op in operations
        )):
            if not isinstance(reviewed, ManagedCapabilityChange) or not await _current_sdk_change(session, key, reviewed):
                return ConfigurationRejected(error=ConfigurationError(
                    code="capability_not_found", message="Managed connector inventory changed",
                ))
            direct_only = reviewed.inventory.capabilities.direct_only
            invalid = validate_direct_tools(direct_only, exposures)
            if invalid is not None:
                return invalid
        exposure = await _prepare_exposure(session, key, exposures, self._defaults, direct_only)
        if isinstance(exposure, ConfigurationRejected):
            return exposure
        changes = tuple(op for op in operations if not isinstance(op, SetToolExposure))
        failure = await self._apply_capabilities(session, key, changes, publish_tool_events=publish_tool_events)
        if failure is None and exposure is not None:
            await save_exposure_state(session, exposure_key(key), exposure)
        return failure

    async def _apply_capabilities(
        self, session: DatabaseSession, key: ConnectorCapabilityDescriptionKey,
        operations: tuple[CapabilityOperation, ...], *, publish_tool_events: bool,
    ) -> MutationFailure | None:
        if key.kind == "sdk":
            await require_managed_permission_target(session, key.connector_id)
        if key.kind == "downstream_mcp" and any(
            isinstance(op, SetCapabilityActivation) and op.capability_kind == "tool" for op in operations
        ):
            row = await session.find_one(CONNECTOR_DEFINITION_TABLE, query_all(Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, key.connector_id)))
            if row is not None and CONNECTOR_DEFINITION_ADAPTER.validate_python(row.document).is_personal:
                return ConfigurationRejected(error=ConfigurationError(
                    code="personal_tool_revision_required", message="Select a personal tool revision for activation",
                ))
        description = self._description_operation(operations)
        if description is not None:
            current = await self._descriptions.get_in_session(session, key)
            conflict = self._description_conflict(description, current)
            if conflict is not None:
                return conflict
        updates = self._policy_updates(key, operations)
        records = await compare_and_set_invocation_policies(session, updates)
        if isinstance(records, ConnectorInvocationPolicyRevisionConflict):
            return records
        for update, record in zip(updates, records, strict=True):
            if record.revision != update.expected_revision:
                await append_event_in_session(session, connector_invocation_policy_changed_event(record))
        await set_statuses_in_session(
            session, self._activation_states(key, operations), publish_tool_events=publish_tool_events,
        )
        if description is not None:
            await self._apply_description(session, description, key, current)
        return None

    @staticmethod
    def _activation_states(
        key: ConnectorCapabilityDescriptionKey, operations: tuple[CapabilityOperation, ...],
    ) -> tuple[CapabilityActivationState, ...]:
        return tuple(
            CapabilityActivationState(
                ref=CapabilityRef(
                    key.kind,
                    key.connector_id,
                    desired.capability_kind,
                    desired.capability_key,
                ),
                activation_status=ActivationStatus(desired.activation_status),
            )
            for desired in operations
            if isinstance(desired, SetCapabilityActivation)
        )

    @staticmethod
    def _policy_updates(
        key: ConnectorCapabilityDescriptionKey, operations: tuple[CapabilityOperation, ...],
    ) -> tuple[ConnectorInvocationPolicyUpdate, ...]:
        return tuple(
            ConnectorInvocationPolicyUpdate(
                key=ConnectorInvocationPolicyKey(
                    key.kind,
                    key.connector_id,
                    desired.capability_key,
                ),
                mode=desired.mode,
                expected_revision=desired.expected_revision,
            )
            for desired in operations
            if isinstance(desired, SetCapabilityInvocationPolicy)
        )

    @staticmethod
    def _description_operation(
        operations: tuple[CapabilityOperation, ...],
    ) -> SetCapabilityDescription | UseSystemCapabilityDescription | None:
        return next(
            (
                operation
                for operation in operations
                if isinstance(
                    operation,
                    (SetCapabilityDescription, UseSystemCapabilityDescription),
                )
            ),
            None,
        )

    def _description_conflict(
        self,
        desired: SetCapabilityDescription | UseSystemCapabilityDescription,
        current: CapabilityDescriptionOverrideState,
    ) -> ConfigurationRejected | None:
        if desired.expected_revision == current.revision:
            return None
        conflict = ConfigurationConflict(
            target="capability_description",
            expected_revision=desired.expected_revision,
            current_revision=current.revision,
        )
        return self.revision_rejection("Capability description", (conflict,))

    @staticmethod
    def revision_rejection(
        label: str, conflicts: tuple[ConfigurationConflict, ...]
    ) -> ConfigurationRejected:
        details = ", ".join(
            f"{conflict.target}: expected revision {conflict.expected_revision}, current revision {conflict.current_revision}"
            for conflict in conflicts
        )
        return ConfigurationRejected(
            error=ConfigurationError(
                code="revision_conflict",
                message=f"{label} revision conflict: {details}",
            ),
            conflicts=conflicts,
        )

    async def _apply_description(
        self,
        session: DatabaseSession,
        desired: SetCapabilityDescription | UseSystemCapabilityDescription,
        key: ConnectorCapabilityDescriptionKey,
        current: CapabilityDescriptionOverrideState,
    ) -> None:
        already_satisfied = (
            isinstance(desired, SetCapabilityDescription)
            and isinstance(current, OverriddenCapabilityDescription)
            and current.description == desired.description
        ) or (
            isinstance(desired, UseSystemCapabilityDescription)
            and isinstance(current, SystemCapabilityDescription)
        )
        if already_satisfied:
            return
        state: Literal["overridden", "system"] = (
            "overridden" if isinstance(desired, SetCapabilityDescription) else "system"
        )
        description = (
            desired.description if isinstance(desired, SetCapabilityDescription) else ""
        )
        await self._descriptions.compare_and_swap_in_session(
            session, key, state, description, desired.expected_revision
        )
