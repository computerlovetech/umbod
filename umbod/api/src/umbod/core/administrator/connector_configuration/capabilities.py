from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from umbod.core.capabilities.descriptions import (
    CapabilityDescription,
    CapabilityDescriptionTargetNotFoundError,
    ConnectorCapabilityDescriptionKey,
    ConnectorKind,
    ConnectorKindMismatchError,
    OverriddenCapabilityDescription,
)
from umbod.core.capabilities.descriptions.overrides import (
    CapabilityDescriptionOverrideState,
)
from umbod.core.capabilities.descriptions.stores.service import (
    ConnectorCapabilityDescriptionOverrideStoreService,
)
from umbod.core.connectors.sdk.managed.administration import (
    ManagedCapabilityChange,
    ManagedSdkAdministration,
    SdkRuntimeUnavailable,
    SdkCapabilitiesNotFound,
)
from umbod.core.connectors.sdk.managed.catalog_models import ManagedInventoryAvailable
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorNotFound
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import DatabaseSession, ReadSession
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.system_settings.ports import ExposureReader
from umbod.core.tool_exposure import ExposureState
from umbod.proxies import Model

from .capability_catalog import (
    CapabilityCatalog,
    CapabilityDeclarations,
    CapabilityProjection,
    set_sdk_capabilities,
)
from .capability_mutation import (
    CapabilityMutation,
    MutationFailure,
    exposure_key,
    validate_direct_tools,
)
from .models import (
    CapabilityDescriptionState,
    CapabilityPatch,
    SetCapabilityActivation,
    SetCapabilityInvocationPolicy,
    SetToolExposure,
)
from .results import ConfigurationError, ConfigurationRejected

type Section = Literal["tools", "prompts", "resources", "description", "exposure"]


@dataclass(frozen=True)
class CapabilitySelection:
    kind: ConnectorKind
    connector_id: str
    include: frozenset[Section]

    @property
    def key(self) -> ConnectorCapabilityDescriptionKey:
        identifier = sdk_permission_id(UUID(self.connector_id)) if self.kind == "sdk" else self.connector_id
        return ConnectorCapabilityDescriptionKey(kind=self.kind, connector_id=identifier)


class SdkConfigurationSelection(CapabilitySelection):
    def __init__(self, identifier: UUID) -> None:
        super().__init__("sdk", str(identifier), frozenset({"tools", "prompts", "resources", "exposure"}))


class Description(Model):
    connector_kind: ConnectorKind
    connector_id: str
    base_description: CapabilityDescription
    effective_description: CapabilityDescription
    override: CapabilityDescriptionState


class Capabilities(CapabilityProjection):
    connector_kind: ConnectorKind
    connector_id: str
    description: Description | None = None
    exposure: ExposureState | None = None


class SdkConfigurationCapabilities(Capabilities):
    direct_only: bool
    override: CapabilityDescriptionState


@dataclass(frozen=True)
class CapabilityManagement:
    catalog: CapabilityCatalog
    descriptions: ConnectorCapabilityDescriptionOverrideStoreService
    mutation: CapabilityMutation
    publishing: ConnectorPublishingStore
    sdk: Callable[[], Awaitable[ManagedSdkAdministration]]
    exposure: ExposureReader

    async def read(self, selection: CapabilitySelection) -> Capabilities:
        declarations = await self.catalog.declarations(selection.kind, selection.connector_id, selection.include)
        return await self._result(selection, declarations, self.catalog, self.descriptions.get, self.exposure.get)

    @staticmethod
    async def _result(
        selection: CapabilitySelection, declarations: CapabilityDeclarations, catalog: CapabilityCatalog,
        read_override: Callable[[ConnectorCapabilityDescriptionKey], Awaitable[CapabilityDescriptionOverrideState]],
        read_exposure: Callable[[str], Awaitable[ExposureState]],
    ) -> Capabilities:
        projection = await catalog.project(selection.key, selection.include, declarations)
        fields = projection.model_dump(exclude_unset=True)
        if isinstance(selection, SdkConfigurationSelection):
            state = await read_override(selection.key)
            result = SdkConfigurationCapabilities(
                connector_kind=selection.kind, connector_id=selection.connector_id,
                override=state.model_dump(exclude={"key"}), direct_only=declarations.requires_direct_tools, **fields,
            )
        else:
            result = Capabilities(connector_kind=selection.kind, connector_id=selection.connector_id, **fields)
        if "exposure" in selection.include:
            exposure = await read_exposure(exposure_key(selection.key))
            effective = exposure.for_deployment(exposure.policy.mode, direct_only=declarations.requires_direct_tools)
            result.exposure = ExposureState.model_validate(effective.model_dump())
        if "description" in selection.include:
            state = await read_override(selection.key)
            result.description = Description(
                connector_kind=selection.kind, connector_id=selection.connector_id,
                base_description=declarations.base_description,
                effective_description=state.description if isinstance(state, OverriddenCapabilityDescription)
                else declarations.base_description,
                override=state.model_dump(exclude={"key"}),
            )
        return result

    async def patch(self, selection: CapabilitySelection, patch: CapabilityPatch) -> Capabilities | MutationFailure:
        changes = tuple(
            op for op in patch.operations if isinstance(op, (SetCapabilityActivation, SetCapabilityInvocationPolicy))
        )
        targets = {(op.capability_kind, op.capability_key) for op in changes}
        sections = {"tool": "tools", "prompt": "prompts", "resource": "resources", "resource_template": "resources"}
        required = {sections[kind] for kind, _ in targets}
        exposures = tuple(op for op in patch.operations if isinstance(op, SetToolExposure))
        if exposures:
            required.add("exposure")
        if len(changes) + len(exposures) != len(patch.operations):
            required.add("description")
        include = selection.include | required
        reviewed: ManagedCapabilityChange | Literal["not_required"] = "not_required"
        if selection.kind == "sdk" and (changes or exposures):
            candidate = await self.validate_sdk(UUID(selection.connector_id), changes)
            if isinstance(candidate, SdkCapabilitiesNotFound):
                return _reject("capability_not_found", "Connector capability not found")
            reviewed = candidate
            declarations = CapabilityDeclarations()
            if "description" in include:
                declarations = await self.catalog.declarations(selection.kind, selection.connector_id, frozenset({"description"}))
            set_sdk_capabilities(declarations, reviewed.inventory)
        else:
            declarations = await self.catalog.declarations(selection.kind, selection.connector_id, include)
            if targets - declarations.identities:
                return _reject("capability_not_found", "Connector capability not found")
        invalid = validate_direct_tools(declarations.requires_direct_tools, exposures)
        if invalid is not None:
            return invalid
        publish = await self._publish_tool_events(selection, changes)

        async def result(session: DatabaseSession) -> Capabilities:
            return await self.result_in_session(session, selection, declarations)

        try:
            return await self.mutation.apply_and_read(
                selection.key, patch.operations, result, reviewed, publish_tool_events=publish,
            )
        except (ManagedConnectorNotFound, ConnectorKindMismatchError, CapabilityDescriptionTargetNotFoundError):
            raise
        except Exception:
            if selection.kind == "sdk":
                raise SdkRuntimeUnavailable() from None
            raise

    async def result_in_session(
        self, session: ReadSession, selection: CapabilitySelection, declarations: CapabilityDeclarations,
    ) -> Capabilities:
        async def override(key: ConnectorCapabilityDescriptionKey) -> CapabilityDescriptionOverrideState:
            return await self.descriptions.get_in_session(session, key)

        async def exposure(key: str) -> ExposureState:
            return await self.mutation.read_exposure(session, key)

        return await self._result(selection, declarations, self.catalog.in_session(session), override, exposure)

    async def _publish_tool_events(
        self, selection: CapabilitySelection, changes: tuple[SetCapabilityActivation | SetCapabilityInvocationPolicy, ...],
    ) -> bool:
        if selection.kind != "downstream_mcp":
            return True
        if not any(isinstance(op, SetCapabilityActivation) and op.capability_kind == "tool" for op in changes):
            return True
        return await self.publishing.is_published(selection.connector_id)

    async def validate_sdk(
        self, connector_id: UUID, changes: tuple[SetCapabilityActivation | SetCapabilityInvocationPolicy, ...],
    ) -> ManagedCapabilityChange | SdkCapabilitiesNotFound:
        if not changes:
            inventory = await self.catalog.sdk.read_inventory(connector_id)
            if not isinstance(inventory, ManagedInventoryAvailable):
                return SdkCapabilitiesNotFound()
            return ManagedCapabilityChange(inventory, "inventory_only")
        administration = await self.sdk()
        return await administration.validate_capability_changes(
            connector_id, frozenset((op.capability_kind, op.capability_key) for op in changes),
            enables_capabilities=any(isinstance(op, SetCapabilityActivation) and op.activation_status == "enabled" for op in changes),
            changes_policy=any(isinstance(op, SetCapabilityInvocationPolicy) for op in changes),
        )


def _reject(code: str, message: str) -> ConfigurationRejected:
    return ConfigurationRejected(error=ConfigurationError(code=code, message=message))
