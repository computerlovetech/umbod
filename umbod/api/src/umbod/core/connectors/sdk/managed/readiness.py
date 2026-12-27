from uuid import UUID

from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from ..contracts import PreparedSdkConnector
from ..draft_validation.models import validated_manifest_snapshot
from ..ports import SdkExecutionError, SdkExecutionTimeout
from ..source import InvalidConnectorSource, as_bundle, source_digest
from ..validation import read_manifest
from .catalog_models import SavedConfiguration, StaleConfiguration
from .configuration_schema import inactive_connector_snapshot
from .evidence import runtime_capabilities, snapshot_digest
from .inventory_registry import MANAGED_TARGETS
from .pinned_source import PinnedSdkBundle, PinnedSdkBundleReader, PinnedSdkSourceUnavailable
from .readiness_ports import (
    ConfigurationReadinessRecheck,
    ManagedSdkPreparationRuntime,
    ManagedSdkReadinessStore,
    SdkReadinessMissing,
    SavedConfigurationGeneration,
)


class SdkPinnedInventoryUnsupported(SdkExecutionError):
    pass


class ManagedSdkReadiness:
    def __init__(
        self,
        source_reader: PinnedSdkBundleReader,
        runtime: ManagedSdkPreparationRuntime,
        store: ManagedSdkReadinessStore,
    ) -> None:
        self._source_reader = source_reader
        self._runtime = runtime
        self._store = store

    async def recheck(self, connector_id: UUID) -> ConfigurationReadinessRecheck:
        try:
            if await self._store.read_status(connector_id) == "not_configured":
                return "not_ready"
            bundle = await self._source_reader.read_pinned_bundle(connector_id)
            prepared = await _prepare_managed_source(self._runtime, bundle)
            configuration = await self._store.begin_configuration_check(connector_id, bundle.pin)
            if not isinstance(configuration, SavedConfigurationGeneration):
                return "not_ready"
            _check_pinned_inventory(prepared, bundle)
            checked = await self._runtime.check_configuration(
                prepared, dict(configuration.values),
            )
            if not checked.valid:
                await self._store.record_rejected(connector_id, configuration.generation)
                return "not_ready"
            return "ready" if await self._store.record_ready(connector_id, configuration.generation) else "not_ready"
        except (PinnedSdkSourceUnavailable, SdkPinnedInventoryUnsupported):
            return "not_ready"
        except SdkExecutionError:
            return "unavailable"

    async def check_proposed(
        self, connector_id: UUID, revision_id: UUID, configuration: SavedConfiguration,
    ) -> ConnectorConfigurationCheckResult:
        bundle = await self._source_reader.read_pinned_bundle(connector_id)
        if bundle.pin.revision.revision_id != revision_id:
            raise StaleConfiguration()
        prepared = await prepare_sdk_bundle(self._runtime, bundle)
        result = await self._runtime.check_configuration(prepared, dict(configuration.values))
        current = await self._source_reader.read_pinned_targets(connector_id)
        if current.pin != bundle.pin:
            raise StaleConfiguration()
        return result

    async def prepare_pinned(self, connector_id: UUID) -> PreparedSdkConnector | SdkReadinessMissing:
        try:
            return await self._prepare_pinned(connector_id)
        except SdkExecutionTimeout:
            raise
        except (PinnedSdkSourceUnavailable, SdkExecutionError):
            return SdkReadinessMissing.NOT_READY

    async def _prepare_pinned(self, connector_id: UUID) -> PreparedSdkConnector:
        bundle = await self._source_reader.read_pinned_bundle(connector_id)
        return await prepare_sdk_bundle(self._runtime, bundle)


async def prepare_sdk_bundle(
    runtime: ManagedSdkPreparationRuntime, bundle: PinnedSdkBundle,
) -> PreparedSdkConnector:
    prepared = await _prepare_managed_source(runtime, bundle)
    _check_pinned_inventory(prepared, bundle)
    return prepared


async def _prepare_managed_source(
    runtime: ManagedSdkPreparationRuntime, bundle: PinnedSdkBundle,
) -> PreparedSdkConnector:
    inventory = bundle.inventory
    if not runtime_capabilities(inventory):
        raise SdkPinnedInventoryUnsupported("Pinned SDK inventory is not supported")
    source = bundle.source
    try:
        digest = source_digest(as_bundle(source.source)).hex()
    except InvalidConnectorSource:
        raise PinnedSdkSourceUnavailable() from None
    if digest != source.source_sha256 or digest != bundle.pin.revision.source_sha256:
        raise PinnedSdkSourceUnavailable()
    prepared = await runtime.prepare(source.source)
    if prepared.source != source.source or prepared.source_sha256 != source.source_sha256:
        raise SdkPinnedInventoryUnsupported("Unsupported pinned SDK source")
    return prepared


def _check_pinned_inventory(prepared: PreparedSdkConnector, bundle: PinnedSdkBundle) -> None:
    try:
        manifest = read_manifest(prepared.manifest)
        snapshot = inactive_connector_snapshot(validated_manifest_snapshot(manifest))
    except (ValueError, SdkExecutionError):
        raise SdkPinnedInventoryUnsupported("Unsupported pinned SDK manifest") from None
    if (
        not MANAGED_TARGETS.matches(manifest, bundle.targets)
        or not snapshot.capabilities.matches(bundle.inventory.capabilities)
        or snapshot_digest(snapshot, bundle.pin) != bundle.snapshot_sha256
    ):
        raise SdkPinnedInventoryUnsupported("Pinned SDK inventory does not match")
