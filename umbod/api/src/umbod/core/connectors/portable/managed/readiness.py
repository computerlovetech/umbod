from uuid import UUID

from ..contracts import PortableHttpAccess, PreparedPortableConnector
from ..ports import PortableExecutionError
from ..validation import json_snapshot
from .catalog_models import ManagedToolInventoryAvailable, SavedConfiguration
from .pinned_source import PinnedPortableSourceReader, PinnedPortableSourceUnavailable
from .readiness_ports import (
    ManagedPortableInventoryReader,
    ManagedPortablePreparationRuntime,
    ManagedPortableReadinessStore,
    PortableReadinessMissing,
    SavedConfigurationGeneration,
)
from .runtime_schema import portable_runtime_schema_supported
from .tool_names import portable_tool_is_addressable

OFFLINE_PORTABLE_HTTP_ACCESS = PortableHttpAccess(frozenset(), frozenset())


class PortablePinnedInventoryUnsupported(PortableExecutionError):
    pass


class ManagedPortableReadiness:
    def __init__(
        self,
        catalog: ManagedPortableInventoryReader,
        source_reader: PinnedPortableSourceReader,
        runtime: ManagedPortablePreparationRuntime,
        store: ManagedPortableReadinessStore,
    ) -> None:
        self._catalog = catalog
        self._source_reader = source_reader
        self._runtime = runtime
        self._store = store

    async def pinned_source_is_available(self, connector_id: UUID) -> bool:
        try:
            await self._source_reader.read_pinned_source(connector_id)
            return True
        except PinnedPortableSourceUnavailable:
            return False

    async def establish(self, connector_id: UUID) -> bool:
        try:
            configuration = await self._store.begin_configuration_check(connector_id)
            if not isinstance(configuration, SavedConfigurationGeneration):
                return False
            prepared = await self._prepare_pinned(connector_id)
            checked = await self._runtime.check_configuration(
                prepared, dict(configuration.values), OFFLINE_PORTABLE_HTTP_ACCESS,
            )
            if checked is not True:
                await self._store.record_rejected(connector_id, configuration.generation)
                return False
            return await self._store.record_ready(connector_id, configuration.generation)
        except (PinnedPortableSourceUnavailable, PortableExecutionError):
            return False

    async def check_proposed(self, connector_id: UUID, configuration: SavedConfiguration) -> bool:
        prepared = await self._prepare_pinned(connector_id)
        return await self._runtime.check_configuration(
            prepared, dict(configuration.values), OFFLINE_PORTABLE_HTTP_ACCESS,
        ) is True

    async def prepare_pinned(self, connector_id: UUID) -> PreparedPortableConnector | PortableReadinessMissing:
        try:
            return await self._prepare_pinned(connector_id)
        except (PinnedPortableSourceUnavailable, PortableExecutionError):
            return PortableReadinessMissing.NOT_READY

    async def _prepare_pinned(self, connector_id: UUID) -> PreparedPortableConnector:
        inventory = await self._catalog.read_tool_inventory(connector_id)
        if not isinstance(inventory, ManagedToolInventoryAvailable) or not inventory.tools:
            raise PortablePinnedInventoryUnsupported("Pinned portable inventory is unavailable")
        if any(
            not portable_tool_is_addressable(tool.operation_name) or not portable_runtime_schema_supported(tool.input_schema)
            for tool in inventory.tools
        ):
            raise PortablePinnedInventoryUnsupported("Pinned portable inventory is not supported")
        source = await self._source_reader.read_pinned_source(connector_id)
        prepared = await self._runtime.prepare(source.source)
        manifest = prepared.manifest
        if manifest["manifest_version"] != 1 or prepared.source != source.source:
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
