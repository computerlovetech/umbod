from uuid import UUID

from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult
from ..contracts import PortableHttpAccess, PreparedPortableConnector
from ..ports import PortableExecutionError
from ..validation import json_snapshot
from .catalog_models import SavedConfiguration
from .evidence import runtime_inventory_tools
from .pinned_source import PinnedPortableBundle, PinnedPortableBundleReader, PinnedPortableSourceUnavailable
from .readiness_ports import (
    ConfigurationReadinessRecheck,
    ManagedPortablePreparationRuntime,
    ManagedPortableReadinessStore,
    PortableReadinessMissing,
    SavedConfigurationGeneration,
)
from .runtime_schema import portable_runtime_schema_supported

OFFLINE_PORTABLE_HTTP_ACCESS = PortableHttpAccess(frozenset())


class PortablePinnedInventoryUnsupported(PortableExecutionError):
    pass


class ManagedPortableReadiness:
    def __init__(
        self,
        source_reader: PinnedPortableBundleReader,
        runtime: ManagedPortablePreparationRuntime,
        store: ManagedPortableReadinessStore,
    ) -> None:
        self._source_reader = source_reader
        self._runtime = runtime
        self._store = store

    async def establish(self, connector_id: UUID) -> bool:
        return await self.recheck(connector_id) == "ready"

    async def recheck(self, connector_id: UUID) -> ConfigurationReadinessRecheck:
        try:
            configuration = await self._store.begin_configuration_check(connector_id)
            if not isinstance(configuration, SavedConfigurationGeneration):
                return "not_ready"
            prepared = await self._prepare_pinned(connector_id)
            checked = await self._runtime.check_configuration(
                prepared, dict(configuration.values),
            )
            if not checked.valid:
                await self._store.record_rejected(connector_id, configuration.generation)
                return "not_ready"
            return "ready" if await self._store.record_ready(connector_id, configuration.generation) else "not_ready"
        except (PinnedPortableSourceUnavailable, PortablePinnedInventoryUnsupported):
            return "not_ready"
        except PortableExecutionError:
            return "unavailable"

    async def check_proposed(
        self, connector_id: UUID, configuration: SavedConfiguration,
    ) -> ConnectorConfigurationCheckResult:
        bundle = await self._source_reader.read_pinned_bundle(connector_id)
        prepared = await prepare_portable_bundle(self._runtime, bundle)
        result = await self._runtime.check_configuration(prepared, dict(configuration.values))
        current = await self._source_reader.read_pinned_http_targets(connector_id)
        if current.pin != bundle.pin:
            raise PortableExecutionError("Portable connector revision changed during configuration check")
        return result

    async def prepare_pinned(self, connector_id: UUID) -> PreparedPortableConnector | PortableReadinessMissing:
        try:
            return await self._prepare_pinned(connector_id)
        except (PinnedPortableSourceUnavailable, PortableExecutionError):
            return PortableReadinessMissing.NOT_READY

    async def _prepare_pinned(self, connector_id: UUID) -> PreparedPortableConnector:
        bundle = await self._source_reader.read_pinned_bundle(connector_id)
        return await prepare_portable_bundle(self._runtime, bundle)


async def prepare_portable_bundle(
    runtime: ManagedPortablePreparationRuntime, bundle: PinnedPortableBundle,
) -> PreparedPortableConnector:
    inventory = bundle.inventory
    if not inventory.tools:
        raise PortablePinnedInventoryUnsupported("Pinned portable inventory is unavailable")
    if not runtime_inventory_tools(inventory):
        raise PortablePinnedInventoryUnsupported("Pinned portable inventory is not supported")
    source = bundle.source
    prepared = await runtime.prepare(source.source)
    manifest = prepared.manifest
    expected_targets = {target.target_id: target.description for target in bundle.http_targets}
    expected_version = 2 if expected_targets else 1
    if (
        manifest["manifest_version"] != expected_version
        or manifest.get("http_targets", {}) != expected_targets
        or prepared.source != source.source
        or prepared.source_sha256 != source.source_sha256
    ):
        raise PortablePinnedInventoryUnsupported("Unsupported pinned portable source")
    expected = sorted(
        (tool.operation_name, tool.description, json_snapshot(tool.input_schema)) for tool in inventory.tools
    )
    actual = sorted(
        (tool["operation_name"], tool["description"], json_snapshot(tool["input_schema"])) for tool in manifest["tools"]
    )
    if actual != expected:
        raise PortablePinnedInventoryUnsupported("Pinned portable inventory does not match")
    if not portable_runtime_schema_supported(manifest["configuration_schema"]) or any(
        not portable_runtime_schema_supported(tool.get("output_schema", {})) for tool in manifest["tools"]
    ):
        raise PortablePinnedInventoryUnsupported("Pinned portable runtime schema is not supported")
    return prepared
