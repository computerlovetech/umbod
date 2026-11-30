from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request

from umbod.core.callers import CallerContext
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthorRequired, PortableConnectorDrafts, require_draft_author,
)

from umbod.core.connectors.portable.contracts import PreparedPortableConnector
from umbod.core.connectors.portable.managed.administration import (
    ManagedPortableAdministration,
    PortableRuntimeUnavailable,
)
from umbod.core.connectors.portable.managed.catalog import PortableConnectorCatalog
from umbod.core.connectors.portable.managed.catalog_models import SavedConfiguration
from umbod.core.connectors.portable.managed.catalog_store import (
    DatabaseManagedConnectorCatalogStore,
)
from umbod.core.connectors.portable.managed.exposure import PORTABLE_SHARED_TOOL_EXPOSURE_MODES
from umbod.core.connectors.portable.managed.pinned_source import DatabasePinnedPortableSourceReader
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable
from umbod.core.connectors.portable.managed.readiness import ManagedPortableReadiness
from umbod.core.connectors.portable.managed.readiness_ports import SavedPortableReadiness
from umbod.core.connectors.portable.managed.readiness_store import DatabaseManagedPortableReadinessStore
from umbod.core.connectors.portable.managed.revision_application import (
    PortableRevisionApplication, RevisionApplyError, RevisionApplyErrorCode,
)
from umbod.core.connectors.portable.managed.revision_application_store import DatabaseRevisionApplicationStore
from umbod.core.connectors.portable.managed.revision_inspection import PortableRevisionInspection
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.core.persistence import ReadSession
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.system_settings.dependencies import (
    AdministratorRole,
    SystemSettingsAccess,
    require_settings_administrator,
)

from .runtime import AdminPortableRuntime


async def get_portable_connector_catalog(
    _administrator: Annotated[
        AdministratorRole, Depends(require_settings_administrator)
    ],
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> PortableConnectorCatalog:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except Exception:
        raise ManagedCatalogUnavailable() from None
    return PortableConnectorCatalog(
        DatabaseManagedConnectorCatalogStore(runtime.database)
    )


PortableCatalogAccess = Annotated[
    PortableConnectorCatalog, Depends(get_portable_connector_catalog)
]


class ConfiguredPortableReadiness:
    def __init__(
        self,
        readiness: ManagedPortableReadiness,
        store: DatabaseManagedPortableReadinessStore,
    ) -> None:
        self._readiness = readiness
        self._store = store

    async def configuration_state(self, connector_id: UUID) -> SavedPortableReadiness:
        return await self._store.read_status(connector_id)

    async def pinned_source_is_available(self, connector_id: UUID) -> bool:
        return await self._readiness.pinned_source_is_available(connector_id)

    async def establish(self, connector_id: UUID) -> bool:
        return await self._readiness.establish(connector_id)

    async def verify_tool_inventory(self, connector_id: UUID) -> bool:
        prepared = await self._readiness.prepare_pinned(connector_id)
        return isinstance(prepared, PreparedPortableConnector)

    async def check_proposed(self, connector_id: UUID, configuration: SavedConfiguration) -> bool:
        return await self._readiness.check_proposed(connector_id, configuration)


class ReadyPortablePublication:
    def __init__(
        self,
        publication: ConnectorPublishingStoreService,
        readiness: DatabaseManagedPortableReadinessStore,
    ) -> None:
        self._publication = publication
        self._readiness = readiness

    async def is_published(self, connector_id: UUID) -> bool:
        return await self._publication.is_published(portable_permission_id(connector_id))

    async def publish_if_ready(self, connector_id: UUID) -> bool:
        async def current_configuration_is_ready(session: ReadSession) -> bool:
            return await self._readiness.is_ready_in_session(session, connector_id)

        return await self._publication.publish_connector_when(
            portable_permission_id(connector_id), current_configuration_is_ready,
        )

    async def unpublish(self, connector_id: UUID) -> None:
        await self._publication.unpublish_connector(portable_permission_id(connector_id))


async def get_portable_connector_administration(
    catalog: PortableCatalogAccess,
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
    request: Request,
) -> ManagedPortableAdministration:
    try:
        runtime = request.state.admin_portable_runtime
        if not isinstance(runtime, AdminPortableRuntime):
            raise PortableRuntimeUnavailable()
        database = factories.persistence_runtime.database
        readiness_store = DatabaseManagedPortableReadinessStore(database)
        readiness = ManagedPortableReadiness(
            DatabasePinnedPortableSourceReader(database), runtime, readiness_store,
        )
        return ManagedPortableAdministration(
            catalog,
            ReadyPortablePublication(await create_connector_publishing_store(database), readiness_store),
            await factories.capability_activation_store.create(),
            DatabaseConnectorInvocationPolicyStore(database),
            ConfiguredPortableReadiness(readiness, readiness_store),
            factories.settings.mcp.connector_tool_exposure_mode in PORTABLE_SHARED_TOOL_EXPOSURE_MODES
            and factories.settings.mcp.auth_mode != "none",
        )
    except Exception:
        raise PortableRuntimeUnavailable() from None


PortableAdministrationAccess = Annotated[
    ManagedPortableAdministration, Depends(get_portable_connector_administration)
]


def require_portable_apply_author(
    _administrator: Annotated[AdministratorRole, Depends(require_settings_administrator)],
    caller: Annotated[CallerContext, Depends(get_caller_context)],
) -> AdministratorDraftAuthor:
    try:
        return AdministratorDraftAuthor(require_draft_author(caller))
    except DraftAuthorRequired:
        raise HTTPException(status_code=401, detail="Unauthorized") from None


PortableApplyAuthor = Annotated[AdministratorDraftAuthor, Depends(require_portable_apply_author)]


async def get_portable_revision_application(
    request: Request,
    _author: PortableApplyAuthor,
    settings: SystemSettingsAccess,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> PortableRevisionApplication:
    try:
        await settings.ensure_ready()
        enabled = await settings.service.allows_portable_connector_drafts()
    except Exception:
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None
    if not enabled:
        raise HTTPException(409, detail={"code": "portable_drafts_disabled"})
    try:
        runtime = request.state.admin_portable_runtime
        if not isinstance(runtime, AdminPortableRuntime):
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
        validator = await runtime.draft_validator()
    except Exception:
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None
    database = factories.persistence_runtime.database
    drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
    validation = PortableDraftValidation(drafts, validator, max_concurrent_validations=1)
    return PortableRevisionApplication(
        DatabaseRevisionApplicationStore(database), PortableRevisionInspection(drafts, validation), runtime,
    )


PortableRevisionApplicationAccess = Annotated[
    PortableRevisionApplication, Depends(get_portable_revision_application)
]
