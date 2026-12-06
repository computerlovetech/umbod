from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.config import AppConfig
from umbod.config.identity_policy import local_development_identity_enabled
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
from umbod.core.connectors.portable.managed.deletion_store import DatabaseManagedConnectorDeletion
from umbod.core.connectors.portable.managed.exposure import PORTABLE_SHARED_TOOL_EXPOSURE_MODES
from umbod.core.connectors.portable.managed.http_authentication import PortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.pinned_source import (
    DatabasePinnedPortableSourceReader, PinnedPortableHttpTargetReader,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorDeletion
from umbod.core.connectors.portable.managed.readiness import ManagedPortableReadiness
from umbod.core.connectors.portable.managed.readiness_ports import ConfigurationReadinessRecheck, SavedPortableReadiness
from umbod.core.connectors.portable.managed.readiness_store import DatabaseManagedPortableReadinessStore
from umbod.core.connectors.portable.managed.revision_application import (
    PortableRevisionApplication, RevisionApplyError, RevisionApplyErrorCode,
)
from umbod.core.connectors.portable.managed.revision_application_store import (
    DatabaseRevisionApplicationStore, DatabaseRevisionReviewStore,
)
from umbod.core.connectors.portable.managed.revision_inspection import (
    CheckedRevisionPair, PortableRevisionInspection, RevisionInspectionFailure,
)
from umbod.core.connectors.portable.managed.revision_review import PortableRevisionReview, RevisionStatusReader
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.core.persistence import Database, ReadSession
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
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


async def get_portable_http_target_reader(
    _administrator: Annotated[AdministratorRole, Depends(require_settings_administrator)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> PinnedPortableHttpTargetReader:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except Exception:
        raise ManagedCatalogUnavailable() from None
    return DatabasePinnedPortableSourceReader(runtime.database)


PortableHttpTargetAccess = Annotated[PinnedPortableHttpTargetReader, Depends(get_portable_http_target_reader)]


async def get_portable_http_authentication(
    _administrator: Annotated[AdministratorRole, Depends(require_settings_administrator)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> DatabasePortableHttpAuthenticationStore:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except Exception:
        raise ManagedCatalogUnavailable() from None
    return DatabasePortableHttpAuthenticationStore(runtime.database, factories.settings.connector_security.configuration_secret)


PortableHttpAuthenticationAccess = Annotated[
    DatabasePortableHttpAuthenticationStore, Depends(get_portable_http_authentication)
]


async def get_portable_connector_deletion(
    _administrator: Annotated[AdministratorRole, Depends(require_settings_administrator)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> ManagedConnectorDeletion:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except Exception:
        raise ManagedCatalogUnavailable() from None
    return DatabaseManagedConnectorDeletion(runtime.database)


PortableDeletionAccess = Annotated[ManagedConnectorDeletion, Depends(get_portable_connector_deletion)]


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

    async def establish(self, connector_id: UUID) -> bool:
        return await self._readiness.establish(connector_id)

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
        publication: ConnectorPublishingStoreService,
        readiness: DatabaseManagedPortableReadinessStore,
        http_authentication: DatabasePortableHttpAuthenticationStore,
    ) -> None:
        self._publication = publication
        self._readiness = readiness
        self._http_authentication = http_authentication

    async def is_published(self, connector_id: UUID) -> bool:
        return await self._publication.is_published(portable_permission_id(connector_id))

    async def publish_if_ready(self, connector_id: UUID) -> bool:
        async def current_revision_is_ready(session: ReadSession) -> bool:
            if not await self._readiness.is_ready_in_session(session, connector_id):
                return False
            return (await self._http_authentication.read_in_session(session, connector_id)).ready

        return await self._publication.publish_connector_when(
            portable_permission_id(connector_id), current_revision_is_ready,
        )

    async def unpublish(self, connector_id: UUID) -> None:
        await self._publication.unpublish_connector(portable_permission_id(connector_id))


async def get_portable_connector_administration(
    catalog: PortableCatalogAccess,
    pins: PortableHttpTargetAccess,
    http_authentication: PortableHttpAuthenticationAccess,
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
            ReadyPortablePublication(await create_connector_publishing_store(database), readiness_store, http_authentication),
            await factories.capability_activation_store.create(),
            DatabaseConnectorInvocationPolicyStore(database),
            ConfiguredPortableReadiness(readiness, readiness_store, pins, http_authentication),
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
    config: Annotated[AppConfig, Depends(get_app_config)],
) -> AdministratorDraftAuthor:
    try:
        return AdministratorDraftAuthor(require_draft_author(
            caller, allow_local_development=local_development_identity_enabled(config),
        ))
    except DraftAuthorRequired:
        raise HTTPException(status_code=401, detail="Unauthorized") from None


PortableApplyAuthor = Annotated[AdministratorDraftAuthor, Depends(require_portable_apply_author)]


class PortableRevisionAuthoring:
    def __init__(self, settings: SystemSettingsAccess) -> None:
        self._settings = settings

    async def enabled(self) -> bool:
        await self._ensure_ready()
        try:
            return await self._settings.service.get_portable_connectors_enabled(self._settings.actor)
        except Exception:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None

    async def allows_application(self) -> bool:
        await self._ensure_ready()
        try:
            return await self._settings.service.allows_portable_connector_drafts()
        except Exception:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None

    async def _ensure_ready(self) -> None:
        try:
            await self._settings.ensure_ready()
        except Exception:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None


def get_portable_revision_authoring(_author: PortableApplyAuthor, settings: SystemSettingsAccess) -> PortableRevisionAuthoring:
    return PortableRevisionAuthoring(settings)


PortableRevisionAuthoringAccess = Annotated[PortableRevisionAuthoring, Depends(get_portable_revision_authoring)]


def get_portable_revision_status_reader(
    _author: PortableApplyAuthor,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> RevisionStatusReader:
    return DatabaseRevisionReviewStore(factories.persistence_runtime.database)


PortableRevisionStatusAccess = Annotated[RevisionStatusReader, Depends(get_portable_revision_status_reader)]


def _portable_revision_runtime(request: Request) -> AdminPortableRuntime:
    runtime = getattr(request.state, "admin_portable_runtime", None)
    if not isinstance(runtime, AdminPortableRuntime):
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
    return runtime


async def _open_revision_inspection(database: Database, runtime: AdminPortableRuntime) -> PortableRevisionInspection:
    try:
        validator = await runtime.draft_validator()
    except Exception:
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None
    drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
    validation = PortableDraftValidation(drafts, validator, max_concurrent_validations=1)
    return PortableRevisionInspection(drafts, validation)


class DeferredPortableRevisionInspection:
    def __init__(self, database: Database, request: Request) -> None:
        self._database = database
        self._request = request

    async def check_exact_pair(
        self, author: AdministratorDraftAuthor, draft_id: UUID, baseline_revision_id: UUID, candidate_revision_id: UUID,
    ) -> CheckedRevisionPair | RevisionInspectionFailure:
        inspection = await _open_revision_inspection(self._database, _portable_revision_runtime(self._request))
        return await inspection.check_exact_pair(author, draft_id, baseline_revision_id, candidate_revision_id)


def get_portable_revision_review(
    request: Request,
    authoring: PortableRevisionAuthoringAccess,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> PortableRevisionReview:
    database = factories.persistence_runtime.database
    return PortableRevisionReview(
        DatabaseRevisionReviewStore(database), DeferredPortableRevisionInspection(database, request), authoring.enabled,
    )


PortableRevisionReviewAccess = Annotated[PortableRevisionReview, Depends(get_portable_revision_review)]


async def get_portable_revision_application(
    request: Request,
    authoring: PortableRevisionAuthoringAccess,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> PortableRevisionApplication:
    if not await authoring.allows_application():
        raise RevisionApplyError(RevisionApplyErrorCode.DRAFTS_DISABLED)
    runtime = _portable_revision_runtime(request)
    database = factories.persistence_runtime.database
    return PortableRevisionApplication(
        DatabaseRevisionApplicationStore(database), await _open_revision_inspection(database, runtime), runtime,
    )


PortableRevisionApplicationAccess = Annotated[
    PortableRevisionApplication, Depends(get_portable_revision_application)
]
