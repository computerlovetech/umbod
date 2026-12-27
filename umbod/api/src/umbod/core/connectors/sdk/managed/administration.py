from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult
from umbod.core.activation.domain import ActivationStatus, ActivationStore
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation import ConnectorInvocationPolicyStore, InvocationPolicyMode
from umbod.core.invocation.tools.configuration_read import ConnectorToolConfigurationSnapshot, read_tool_configuration_snapshots

from .catalog import SdkConnectorCatalog, check_configuration
from .catalog_models import (
    ConfigurationRejection,
    ManagedConnectorConfiguration,
    ManagedInventory,
    ManagedInventoryAvailable,
    SavedConfiguration,
    StaleConfiguration,
)
from .evidence import runtime_capabilities
from .pinned_source import PinnedSdkSourceUnavailable
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .readiness import SdkPinnedInventoryUnsupported
from .readiness_ports import ConfigurationReadinessRecheck, SavedSdkReadiness
from .target_readiness import TargetBlocker, TargetSupport


type SdkRuntimeBlocker = TargetBlocker | Literal[
    "unsupported_deployment", "unsupported_inventory", "pinned_source_unavailable", "temporarily_unavailable",
]
type SdkRuntimeSupport = SdkRuntimeBlocker | Literal["supported"]
type SdkRuntimeDiagnostic = SdkRuntimeBlocker | SavedSdkReadiness | Literal["preparation_failed"]


class SdkRuntimeReadiness(Protocol):
    async def require_pin(self, connector_id: UUID) -> None: ...

    async def target_support(self, connector_id: UUID) -> TargetSupport: ...

    async def has_authored_description(self, connector_id: UUID) -> bool: ...

    async def configuration_state(self, connector_id: UUID) -> SavedSdkReadiness: ...

    async def recheck(self, connector_id: UUID) -> ConfigurationReadinessRecheck: ...

    async def verify_inventory(self, connector_id: UUID) -> bool: ...

    async def check_proposed(
        self, connector_id: UUID, revision_id: UUID, configuration: SavedConfiguration,
    ) -> ConnectorConfigurationCheckResult: ...


@dataclass(frozen=True, slots=True)
class SetupPublication:
    setup_id: UUID
    expected_revision_id: UUID


type PublicationSource = SetupPublication | Literal["direct"]


class SdkPublication(Protocol):
    async def setup_matches(self, connector_id: UUID, source: SetupPublication) -> bool: ...

    async def is_published(self, connector_id: UUID) -> bool: ...

    async def publish_if_ready(self, connector_id: UUID, source: PublicationSource, expected_revision: str) -> bool: ...

    async def unpublish(self, connector_id: UUID) -> None: ...


@dataclass(frozen=True, slots=True)
class SdkToolRuntimeState:
    operation_name: str
    enabled: bool
    can_enable: bool
    invocation_mode: InvocationPolicyMode
    policy_revision: int


@dataclass(frozen=True, slots=True)
class SdkRuntimeStatus:
    supported: bool
    published: bool
    ready: bool
    can_publish: bool
    diagnostic: SdkRuntimeDiagnostic


@dataclass(frozen=True, slots=True)
class SdkConnectorRuntimeState(SdkRuntimeStatus):
    tools: tuple[SdkToolRuntimeState, ...]


@dataclass(frozen=True, slots=True)
class ManagedCapabilityChange:
    inventory: ManagedInventoryAvailable
    expected: ManagedConnectorConfiguration | Literal["inventory_only"]


@dataclass(frozen=True, slots=True)
class SdkCapabilitiesNotFound:
    pass


class SdkRuntimeConflict(Exception):
    def __init__(self, reason: SdkRuntimeDiagnostic) -> None:
        self.reason = reason


class SdkRuntimeUnavailable(Exception):
    pass


class ManagedSdkAdministration:
    def __init__(
        self,
        catalog: SdkConnectorCatalog,
        publication: SdkPublication,
        activation: ActivationStore,
        policies: ConnectorInvocationPolicyStore,
        readiness: SdkRuntimeReadiness,
        supported_deployment: bool,
    ) -> None:
        self._catalog = catalog
        self._publication = publication
        self._activation = activation
        self._policies = policies
        self._readiness = readiness
        self._supported_deployment = supported_deployment

    async def runtime_status(self, connector_id: UUID) -> SdkRuntimeStatus:
        inventory = await self._catalog.read_inventory(connector_id)
        return await self._runtime_status(connector_id, inventory)

    async def _runtime_status(self, connector_id: UUID, inventory: ManagedInventory) -> SdkRuntimeStatus:
        support = await self._runtime_support(connector_id, inventory)
        if support == "supported":
            support = await self._target_support(connector_id)
        supported = support == "supported"
        diagnostic = await self._configuration_state(connector_id) if support == "supported" else support
        published = await _confirmed(self._publication.is_published(connector_id))
        return SdkRuntimeStatus(
            supported=supported, published=published, ready=diagnostic == "ready",
            can_publish=supported and diagnostic in ("ready", "unchecked", "rejected"), diagnostic=diagnostic,
        )

    async def runtime_state(self, connector_id: UUID) -> SdkConnectorRuntimeState:
        inventory = await self._catalog.read_inventory(connector_id)
        status = await self._runtime_status(connector_id, inventory)
        tools = tuple(
            SdkToolRuntimeState(
                operation_name=tool.operation_name,
                enabled=tool.activation_status == ActivationStatus.ENABLED,
                can_enable=status.supported,
                invocation_mode=tool.invocation_mode,
                policy_revision=tool.policy_revision,
            )
            for tool in await self._read_tool_configuration(connector_id, inventory)
        )
        return SdkConnectorRuntimeState(
            supported=status.supported, published=status.published, ready=status.ready,
            can_publish=status.can_publish, diagnostic=status.diagnostic, tools=tools,
        )

    async def publish(self, connector_id: UUID) -> None:
        await self._publish(connector_id, "direct")

    async def publish_setup(self, connector_id: UUID, setup_id: UUID, expected_revision_id: UUID) -> None:
        source = SetupPublication(setup_id, expected_revision_id)
        if not await _confirmed(self._publication.setup_matches(connector_id, source)):
            raise SdkRuntimeConflict("unchecked")
        await self._publish(connector_id, source)

    async def unpublish(self, connector_id: UUID) -> None:
        await self._catalog.require_connector(connector_id)
        await _confirmed(self._publication.unpublish(connector_id))

    async def _read_tool_configuration(
        self, connector_id: UUID, inventory: ManagedInventory,
    ) -> tuple[ConnectorToolConfigurationSnapshot, ...]:
        return await _confirmed(read_tool_configuration_snapshots(
            "sdk", sdk_permission_id(connector_id), _operation_names(inventory), self._activation, self._policies,
        ))

    async def validate_capability_changes(
        self,
        connector_id: UUID,
        identities: frozenset[tuple[CapabilityKind, str]],
        *,
        enables_capabilities: bool,
        changes_policy: bool,
    ) -> ManagedCapabilityChange | SdkCapabilitiesNotFound:
        inventory = await self._catalog.read_inventory(connector_id)
        if not isinstance(inventory, ManagedInventoryAvailable) or identities - inventory.capabilities.identities:
            return SdkCapabilitiesNotFound()
        if not enables_capabilities and not changes_policy:
            return ManagedCapabilityChange(inventory, "inventory_only")
        await self._require_runtime_support(connector_id, inventory)
        expected = await _confirmed(self._catalog.read_configuration(connector_id))
        if enables_capabilities:
            await self._require_targets(connector_id)
            if not await _confirmed(self._readiness.verify_inventory(connector_id)):
                raise SdkRuntimeConflict("preparation_failed")
        return ManagedCapabilityChange(inventory, expected)

    async def check_configuration(
        self, snapshot: ManagedConnectorConfiguration, values: Mapping[str, object],
    ) -> ConnectorConfigurationCheckResult | ConfigurationRejection:
        configuration = check_configuration(snapshot.fields, values)
        if not isinstance(configuration, SavedConfiguration):
            return configuration
        connector_id = snapshot.connector.connector_id
        checked = await self.check_settings(connector_id, UUID(snapshot.active_revision_id), configuration)
        current = await self._catalog.read_configuration(connector_id)
        if current.active_revision_id != snapshot.active_revision_id or current.revision != snapshot.revision:
            raise StaleConfiguration()
        return checked

    async def check_settings(
        self, connector_id: UUID, revision_id: UUID, configuration: SavedConfiguration,
    ) -> ConnectorConfigurationCheckResult:
        inventory = await self._catalog.read_inventory(connector_id)
        await self._require_runtime_support(connector_id, inventory)
        try:
            return await self._readiness.check_proposed(connector_id, revision_id, configuration)
        except PinnedSdkSourceUnavailable:
            raise SdkRuntimeConflict("pinned_source_unavailable") from None
        except SdkPinnedInventoryUnsupported:
            raise SdkRuntimeConflict("unsupported_inventory") from None
        except (ManagedConnectorNotFound, StaleConfiguration):
            raise
        except Exception:
            raise SdkRuntimeUnavailable() from None

    async def _publish(self, connector_id: UUID, source: PublicationSource) -> None:
        inventory = await self._catalog.read_inventory(connector_id)
        await self._require_runtime_support(connector_id, inventory)
        await self._require_targets(connector_id)
        expected = await _confirmed(self._catalog.read_configuration(connector_id))
        if await _confirmed(self._publication.is_published(connector_id)):
            if await _confirmed(self._publication.publish_if_ready(connector_id, source, expected.revision)):
                return
        readiness = await _confirmed(self._readiness.recheck(connector_id))
        if readiness == "unavailable":
            raise SdkRuntimeUnavailable()
        if readiness == "not_ready":
            diagnostic = await self._configuration_state(connector_id)
            if diagnostic == "temporarily_unavailable":
                raise SdkRuntimeUnavailable()
            reason = "preparation_failed" if diagnostic in ("ready", "unchecked") else diagnostic
            raise SdkRuntimeConflict(reason)
        checked = await _confirmed(self._catalog.read_configuration(connector_id))
        if (checked.active_revision_id, checked.generation) != (expected.active_revision_id, expected.generation):
            raise SdkRuntimeConflict("unchecked")
        if not await _confirmed(self._publication.publish_if_ready(connector_id, source, checked.revision)):
            raise SdkRuntimeConflict("unchecked")

    async def _runtime_support(self, connector_id: UUID, inventory: ManagedInventory) -> SdkRuntimeSupport:
        if not self._supported_deployment:
            return "unsupported_deployment"
        try:
            if not runtime_capabilities(inventory) or not await self._readiness.has_authored_description(connector_id):
                return "unsupported_inventory"
            await self._readiness.require_pin(connector_id)
            return "supported"
        except PinnedSdkSourceUnavailable:
            return "pinned_source_unavailable"
        except ManagedCatalogUnavailable:
            return "temporarily_unavailable"

    async def _target_support(self, connector_id: UUID) -> SdkRuntimeSupport:
        try:
            return await self._readiness.target_support(connector_id)
        except PinnedSdkSourceUnavailable:
            return "pinned_source_unavailable"
        except ManagedCatalogUnavailable:
            return "temporarily_unavailable"

    async def _require_targets(self, connector_id: UUID) -> None:
        _check_support(await self._target_support(connector_id))

    async def _require_runtime_support(self, connector_id: UUID, inventory: ManagedInventory) -> None:
        _check_support(await self._runtime_support(connector_id, inventory))

    async def _configuration_state(self, connector_id: UUID) -> SavedSdkReadiness | Literal["temporarily_unavailable"]:
        try:
            return await self._readiness.configuration_state(connector_id)
        except ManagedCatalogUnavailable:
            return "temporarily_unavailable"


def _check_support(support: SdkRuntimeSupport) -> None:
    if support == "temporarily_unavailable":
        raise SdkRuntimeUnavailable()
    if support != "supported":
        raise SdkRuntimeConflict(support)


def _operation_names(inventory: ManagedInventory) -> tuple[str, ...]:
    if isinstance(inventory, ManagedInventoryAvailable):
        return tuple(tool.operation_name for tool in inventory.capabilities.tools)
    return ()


async def _confirmed[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except ManagedConnectorNotFound:
        raise
    except Exception:
        raise SdkRuntimeUnavailable() from None
