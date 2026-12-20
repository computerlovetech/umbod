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
from umbod.core.connectors.portable.managed.administration import (
    ManagedPortableAdministration,
    PortableRuntimeUnavailable,
    PortableToolsNotFound,
)
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedToolInventoryAvailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedConnectorNotFound
from umbod.core.identity.portable import portable_permission_id
from umbod.core.persistence import DatabaseSession
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.system_settings.ports import ExposureReader
from umbod.core.tool_exposure import ExposureState
from umbod.proxies import Model

from .capability_catalog import (
    CapabilityCatalog,
    CapabilityDeclarations,
    CapabilityProjection,
    set_portable_tools,
)
from .connector_configuration.capability_mutation import (
    CapabilityMutation,
    MutationFailure,
    exposure_key,
    validate_direct_tools,
)
from .connector_configuration.models import (
    CapabilityDescriptionState,
    CapabilityPatch,
    SetCapabilityActivation,
    SetCapabilityInvocationPolicy,
    SetToolExposure,
)
from .connector_configuration.results import ConfigurationError, ConfigurationRejected

type Section = Literal["tools", "prompts", "resources", "description", "exposure"]


@dataclass(frozen=True)
class CapabilitySelection:
    kind: ConnectorKind
    connector_id: str
    include: frozenset[Section]

    @property
    def key(self) -> ConnectorCapabilityDescriptionKey:
        identifier = portable_permission_id(UUID(self.connector_id)) if self.kind == "portable" else self.connector_id
        return ConnectorCapabilityDescriptionKey(kind=self.kind, connector_id=identifier)


class PortableConfigurationSelection(CapabilitySelection):
    def __init__(self, identifier: UUID) -> None:
        super().__init__("portable", str(identifier), frozenset({"tools", "exposure"}))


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


class PortableConfigurationCapabilities(Capabilities):
    override: CapabilityDescriptionState


@dataclass(frozen=True)
class CapabilityManagement:
    catalog: CapabilityCatalog
    descriptions: ConnectorCapabilityDescriptionOverrideStoreService
    mutation: CapabilityMutation
    publishing: ConnectorPublishingStore
    portable: Callable[[], Awaitable[ManagedPortableAdministration]]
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
        if isinstance(selection, PortableConfigurationSelection):
            state = await read_override(selection.key)
            result = PortableConfigurationCapabilities(
                connector_kind=selection.kind, connector_id=selection.connector_id,
                override=state.model_dump(exclude={"key"}), **fields,
            )
        else:
            result = Capabilities(connector_kind=selection.kind, connector_id=selection.connector_id, **fields)
        if "exposure" in selection.include:
            exposure = await read_exposure(exposure_key(selection.key))
            result.exposure = ExposureState.model_validate(exposure.model_dump())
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
        if selection.kind == "portable" and any(kind != "tool" for kind, _ in targets):
            return _reject("unsupported_capability", "Portable connectors support tools only")
        sections = {"tool": "tools", "prompt": "prompts", "resource": "resources", "resource_template": "resources"}
        required = {sections[kind] for kind, _ in targets}
        exposures = tuple(op for op in patch.operations if isinstance(op, SetToolExposure))
        if exposures:
            required.add("exposure")
        if len(changes) + len(exposures) != len(patch.operations):
            required.add("description")
        include = selection.include | required
        if selection.kind == "portable" and changes:
            inventory = await self._validate_portable(UUID(selection.connector_id), changes)
            if isinstance(inventory, PortableToolsNotFound):
                return _reject("portable_tool_not_found", "Portable tool not found")
            declarations = CapabilityDeclarations()
            if "description" in include:
                declarations = await self.catalog.declarations(selection.kind, selection.connector_id, frozenset({"description"}))
            set_portable_tools(declarations, inventory)
        else:
            declarations = await self.catalog.declarations(selection.kind, selection.connector_id, include)
            if targets - declarations.identities:
                return _reject("capability_not_found", "Connector capability not found")
        invalid = validate_direct_tools(declarations.requires_direct_tools, exposures)
        if invalid is not None:
            return invalid
        publish = await self._publish_tool_events(selection, changes)

        async def result(session: DatabaseSession) -> Capabilities:
            async def override(key: ConnectorCapabilityDescriptionKey) -> CapabilityDescriptionOverrideState:
                return await self.descriptions.get_in_session(session, key)

            async def exposure(key: str) -> ExposureState:
                return await self.mutation.read_exposure(session, key)

            return await self._result(selection, declarations, self.catalog.in_session(session), override, exposure)

        try:
            return await self.mutation.apply_and_read(selection.key, patch.operations, result, publish_tool_events=publish)
        except (ManagedConnectorNotFound, ConnectorKindMismatchError, CapabilityDescriptionTargetNotFoundError):
            raise
        except Exception:
            if selection.kind == "portable":
                raise PortableRuntimeUnavailable() from None
            raise

    async def _publish_tool_events(
        self, selection: CapabilitySelection, changes: tuple[SetCapabilityActivation | SetCapabilityInvocationPolicy, ...],
    ) -> bool:
        if selection.kind != "downstream_mcp":
            return True
        if not any(isinstance(op, SetCapabilityActivation) and op.capability_kind == "tool" for op in changes):
            return True
        return await self.publishing.is_published(selection.connector_id)

    async def _validate_portable(
        self, connector_id: UUID, changes: tuple[SetCapabilityActivation | SetCapabilityInvocationPolicy, ...],
    ) -> ManagedToolInventoryAvailable | PortableToolsNotFound:
        administration = await self.portable()
        return await administration.validate_tool_configuration_changes(
            connector_id, frozenset(op.capability_key for op in changes),
            enables_tools=any(isinstance(op, SetCapabilityActivation) and op.activation_status == "enabled" for op in changes),
            changes_policy=any(isinstance(op, SetCapabilityInvocationPolicy) for op in changes),
        )


def _reject(code: str, message: str) -> ConfigurationRejected:
    return ConfigurationRejected(error=ConfigurationError(code=code, message=message))
