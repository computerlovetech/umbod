from dataclasses import dataclass
from uuid import UUID

from tests.support.sdk_configuration import save_settings
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.managed.readiness import ManagedSdkReadiness
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.infrastructure import open_sdk_draft_validator, open_sdk_tool_runtime
from umbod.mcp.connectors.sdk.code_names import sdk_code_function


@dataclass(frozen=True)
class _Package:
    source: str

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        directory, = package.directories
        return {directory: self.source}


@dataclass(frozen=True)
class ManagedSource:
    identifier: UUID
    directory: str

    @property
    def identity(self) -> str:
        return sdk_permission_id(self.identifier)

    def route(self, operation: str) -> str:
        return sdk_public_tool_name(self.identifier, self.directory, operation)

    def code(self, operation: str) -> str:
        return sdk_code_function(self.identifier, self.directory, operation)


async def deploy_source(database: Database, directory: str, source: str, tool_status: ActivationStatus) -> ManagedSource:
    package = InstalledPackage("client-test", "/private/client-test.dist-info", (directory,))
    async with open_sdk_draft_validator(max_processes=1, deadline_seconds=8) as validator:
        result = await reconcile_installed(database, InstalledSelection(1, (package,)), validator, _Package(source))
        assert result is ReconcileResult.APPLIED
    installed, = await DatabaseManagedConnectorCatalogStore(database).list_connectors()
    connector = ManagedSource(installed.connector_id, directory)
    await save_settings(database, connector.identifier, {"workspace": "Workspace"})
    pins = DatabasePinnedSdkSourceReader(database)
    async with open_sdk_tool_runtime() as runtime:
        readiness = ManagedSdkReadiness(pins, runtime, DatabaseManagedSdkReadinessStore(database))
        assert await readiness.recheck(connector.identifier) == "ready"
    publishing = await create_connector_publishing_store(database)
    await publishing.publish_connector(connector.identity)
    activation = await create_capability_activation_store(database)
    bundle = await pins.read_pinned_bundle(connector.identifier)
    for kind, key in bundle.inventory.capabilities.identities:
        await activation.set_status(
            CapabilityRef("sdk", connector.identity, kind, key),
            tool_status if kind == "tool" else ActivationStatus.ENABLED,
        )
    return connector
