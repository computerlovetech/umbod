from uuid import UUID

from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.api.manifest import MANIFEST_TARGETS
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.activation.domain import ActivationStore
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.core.persistence import Database, ReadSession
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService

from ..contracts import PreparedSdkConnector
from ..setup.service import saved_setup_matches
from .administration import ManagedSdkAdministration, PublicationSource, SetupPublication
from .catalog import SdkConnectorCatalog
from .catalog_models import SavedConfiguration
from .catalog_store import DatabaseManagedConnectorCatalogStore
from .configuration_evidence import read_configuration_evidence
from .http_authentication_store import DatabaseSdkHttpAuthenticationStore
from .pinned_source import DatabasePinnedSdkSourceReader, PinnedTargetReader
from .readiness import ManagedSdkReadiness
from .readiness_ports import ConfigurationReadinessRecheck, ManagedSdkPreparationRuntime, SavedSdkReadiness
from .readiness_store import DatabaseManagedSdkReadinessStore
from .target_readiness import TargetCheck, TargetReadiness, TargetSupport


def create_target_readiness(database: Database, http: DatabaseSdkHttpAuthenticationStore) -> TargetReadiness:
    checks = (TargetCheck(HTTP_DECLARATIONS.kind, "missing_http_authentication", http),)
    if {check.kind for check in checks} != {item.kind for item in MANIFEST_TARGETS.declarations}:
        raise ValueError("Missing SDK target readiness strategy")
    return TargetReadiness(database, *checks)


class ConfiguredSdkReadiness:
    def __init__(
        self,
        readiness: ManagedSdkReadiness,
        store: DatabaseManagedSdkReadinessStore,
        pins: PinnedTargetReader,
        targets: TargetReadiness,
    ) -> None:
        self._readiness = readiness
        self._store = store
        self._pins = pins
        self._targets = targets

    async def configuration_state(self, connector_id: UUID) -> SavedSdkReadiness:
        return await self._store.read_status(connector_id)

    async def require_pin(self, connector_id: UUID) -> None:
        await self._pins.read_pinned_targets(connector_id)

    async def target_support(self, connector_id: UUID) -> TargetSupport:
        return await self._targets.support(connector_id)

    async def has_authored_description(self, connector_id: UUID) -> bool:
        return await self._store.has_authored_description(connector_id)

    async def recheck(self, connector_id: UUID) -> ConfigurationReadinessRecheck:
        return await self._readiness.recheck(connector_id)

    async def verify_inventory(self, connector_id: UUID) -> bool:
        prepared = await self._readiness.prepare_pinned(connector_id)
        return isinstance(prepared, PreparedSdkConnector)

    async def check_proposed(
        self, connector_id: UUID, revision_id: UUID, configuration: SavedConfiguration,
    ) -> ConnectorConfigurationCheckResult:
        return await self._readiness.check_proposed(connector_id, revision_id, configuration)


class ReadySdkPublication:
    def __init__(
        self,
        database: Database,
        publication: ConnectorPublishingStoreService,
        readiness: DatabaseManagedSdkReadinessStore,
        targets: TargetReadiness,
    ) -> None:
        self._database = database
        self._publication = publication
        self._readiness = readiness
        self._targets = targets

    async def setup_matches(self, connector_id: UUID, source: SetupPublication) -> bool:
        async with self._database.read_session() as session:
            report = await self._targets.assess(session, connector_id)
            return await saved_setup_matches(
                session, connector_id, source.setup_id, source.expected_revision_id, report,
            )

    async def is_published(self, connector_id: UUID) -> bool:
        return await self._publication.is_published(sdk_permission_id(connector_id))

    async def publish_if_ready(self, connector_id: UUID, source: PublicationSource, expected_revision: str) -> bool:
        async def current_revision_is_ready(session: ReadSession) -> bool:
            if (await read_configuration_evidence(session, connector_id)).current.revision != expected_revision:
                return False
            if not await self._readiness.is_ready_in_session(session, connector_id):
                return False
            report = await self._targets.assess(session, connector_id)
            if report.support != "supported" or source == "direct":
                return report.support == "supported"
            return await saved_setup_matches(
                session, connector_id, source.setup_id, source.expected_revision_id, report,
            )

        return await self._publication.publish_connector_when(
            sdk_permission_id(connector_id), current_revision_is_ready,
        )

    async def unpublish(self, connector_id: UUID) -> None:
        await self._publication.unpublish_connector(sdk_permission_id(connector_id))


async def create_managed_sdk_administration(
    database: Database,
    runtime: ManagedSdkPreparationRuntime,
    http_authentication: DatabaseSdkHttpAuthenticationStore,
    *,
    supported_deployment: bool,
) -> ManagedSdkAdministration:
    return await compose_managed_sdk_administration(
        database, runtime, http_authentication,
        catalog=SdkConnectorCatalog(DatabaseManagedConnectorCatalogStore(database)),
        pins=DatabasePinnedSdkSourceReader(database),
        activation=await create_capability_activation_store(database),
        supported_deployment=supported_deployment,
    )


async def compose_managed_sdk_administration(
    database: Database,
    runtime: ManagedSdkPreparationRuntime,
    http_authentication: DatabaseSdkHttpAuthenticationStore,
    *,
    catalog: SdkConnectorCatalog,
    pins: PinnedTargetReader,
    activation: ActivationStore,
    supported_deployment: bool,
) -> ManagedSdkAdministration:
    targets = create_target_readiness(database, http_authentication)
    readiness_store = DatabaseManagedSdkReadinessStore(database)
    readiness = ManagedSdkReadiness(
        DatabasePinnedSdkSourceReader(database), runtime, readiness_store,
    )
    return ManagedSdkAdministration(
        catalog,
        ReadySdkPublication(database, await create_connector_publishing_store(database), readiness_store, targets),
        activation,
        DatabaseConnectorInvocationPolicyStore(database),
        ConfiguredSdkReadiness(readiness, readiness_store, pins, targets),
        supported_deployment,
    )
