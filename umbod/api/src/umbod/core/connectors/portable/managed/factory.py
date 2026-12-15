from uuid import UUID

from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.activation.domain import ActivationStore
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.core.persistence import Database, ReadSession
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService

from ..contracts import PreparedPortableConnector
from ..setup.service import saved_setup_matches
from .administration import ManagedPortableAdministration, PublicationSource, SetupPublication
from .catalog import PortableConnectorCatalog
from .catalog_models import SavedConfiguration
from .catalog_store import DatabaseManagedConnectorCatalogStore
from .http_authentication import PortableHttpAuthenticationStore
from .http_authentication_store import DatabasePortableHttpAuthenticationStore
from .pinned_source import DatabasePinnedPortableSourceReader, PinnedPortableHttpTargetReader
from .readiness import ManagedPortableReadiness
from .readiness_ports import ConfigurationReadinessRecheck, ManagedPortablePreparationRuntime, SavedPortableReadiness
from .readiness_store import DatabaseManagedPortableReadinessStore


class ConfiguredPortableReadiness:
    def __init__(
        self,
        readiness: ManagedPortableReadiness,
        store: DatabaseManagedPortableReadinessStore,
        pins: PinnedPortableHttpTargetReader,
        http_authentication: PortableHttpAuthenticationStore,
    ) -> None:
        self._readiness = readiness
        self._store = store
        self._pins = pins
        self._http_authentication = http_authentication

    async def configuration_state(self, connector_id: UUID) -> SavedPortableReadiness:
        return await self._store.read_status(connector_id)

    async def require_pin(self, connector_id: UUID) -> None:
        await self._pins.read_pinned_http_targets(connector_id)

    async def http_authentication_available(self, connector_id: UUID) -> bool:
        return (await self._http_authentication.read(connector_id)).ready

    async def has_authored_description(self, connector_id: UUID) -> bool:
        return await self._store.has_authored_description(connector_id)

    async def recheck(self, connector_id: UUID) -> ConfigurationReadinessRecheck:
        return await self._readiness.recheck(connector_id)

    async def verify_tool_inventory(self, connector_id: UUID) -> bool:
        prepared = await self._readiness.prepare_pinned(connector_id)
        return isinstance(prepared, PreparedPortableConnector)

    async def check_proposed(
        self, connector_id: UUID, configuration: SavedConfiguration,
    ) -> ConnectorConfigurationCheckResult:
        return await self._readiness.check_proposed(connector_id, configuration)


class ReadyPortablePublication:
    def __init__(
        self,
        database: Database,
        publication: ConnectorPublishingStoreService,
        readiness: DatabaseManagedPortableReadinessStore,
        http_authentication: DatabasePortableHttpAuthenticationStore,
    ) -> None:
        self._database = database
        self._publication = publication
        self._readiness = readiness
        self._http_authentication = http_authentication

    async def setup_matches(self, connector_id: UUID, source: SetupPublication) -> bool:
        async with self._database.read_session() as session:
            snapshot = await self._http_authentication.read_in_session(session, connector_id)
            return await saved_setup_matches(
                session, connector_id, source.setup_id, source.expected_revision_id, snapshot,
            )

    async def is_published(self, connector_id: UUID) -> bool:
        return await self._publication.is_published(portable_permission_id(connector_id))

    async def publish_if_ready(self, connector_id: UUID, source: PublicationSource) -> bool:
        async def current_revision_is_ready(session: ReadSession) -> bool:
            if not await self._readiness.is_ready_in_session(session, connector_id):
                return False
            snapshot = await self._http_authentication.read_in_session(session, connector_id)
            if not snapshot.ready or source == "direct":
                return snapshot.ready
            return await saved_setup_matches(
                session, connector_id, source.setup_id, source.expected_revision_id, snapshot,
            )

        return await self._publication.publish_connector_when(
            portable_permission_id(connector_id), current_revision_is_ready,
        )

    async def unpublish(self, connector_id: UUID) -> None:
        await self._publication.unpublish_connector(portable_permission_id(connector_id))


async def create_managed_portable_administration(
    database: Database,
    runtime: ManagedPortablePreparationRuntime,
    http_authentication: DatabasePortableHttpAuthenticationStore,
    *,
    supported_deployment: bool,
) -> ManagedPortableAdministration:
    return await compose_managed_portable_administration(
        database, runtime, http_authentication,
        catalog=PortableConnectorCatalog(DatabaseManagedConnectorCatalogStore(database)),
        pins=DatabasePinnedPortableSourceReader(database),
        activation=await create_capability_activation_store(database),
        supported_deployment=supported_deployment,
    )


async def compose_managed_portable_administration(
    database: Database,
    runtime: ManagedPortablePreparationRuntime,
    http_authentication: DatabasePortableHttpAuthenticationStore,
    *,
    catalog: PortableConnectorCatalog,
    pins: PinnedPortableHttpTargetReader,
    activation: ActivationStore,
    supported_deployment: bool,
) -> ManagedPortableAdministration:
    readiness_store = DatabaseManagedPortableReadinessStore(database)
    readiness = ManagedPortableReadiness(
        DatabasePinnedPortableSourceReader(database), runtime, readiness_store,
    )
    return ManagedPortableAdministration(
        catalog,
        ReadyPortablePublication(database, await create_connector_publishing_store(database), readiness_store, http_authentication),
        activation,
        DatabaseConnectorInvocationPolicyStore(database),
        ConfiguredPortableReadiness(readiness, readiness_store, pins, http_authentication),
        supported_deployment,
    )
