from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request

from umbod.config import AppConfig
from umbod.config.identity_policy import local_development_identity_enabled
from umbod.core.callers import CallerContext
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation
from umbod.core.connectors.portable.draft_validation.ports import DraftValidatorStartupUnavailable
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthorRequired, PortableConnectorDrafts, require_draft_author,
)

from umbod.core.connectors.portable.managed.http_revision import ApplyPortableRevision, RevisionDependencies
from umbod.core.connectors.portable.managed.administration import (
    ManagedPortableAdministration,
    PortableRuntimeUnavailable,
)
from umbod.core.connectors.portable.managed.catalog import PortableConnectorCatalog
from umbod.core.connectors.portable.managed.catalog_store import (
    DatabaseManagedConnectorCatalogStore,
)
from umbod.core.connectors.portable.managed.deletion_store import DatabaseManagedConnectorDeletion
from umbod.core.connectors.portable.managed.exposure import supports_portable_tools
from umbod.core.connectors.portable.managed.factory import compose_managed_portable_administration
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.pinned_source import (
    DatabasePinnedPortableSourceReader, PinnedTargetReader,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorDeletion, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.revision_application import (
    PortableRevisionApplication, RevisionApplyError, RevisionApplyErrorCode,
)
from umbod.core.connectors.portable.managed.http_revision_store import revision_targets
from umbod.core.connectors.portable.managed.revision_application_store import (
    DatabaseRevisionApplicationStore, DatabaseRevisionReviewStore,
)
from umbod.core.connectors.portable.managed.revision_inspection import (
    CheckedRevisionPair, PortableRevisionInspection, RevisionInspectionFailure,
)
from umbod.core.connectors.portable.managed.revision_review import PortableRevisionReview, RevisionReviewReader, RevisionStatusReader
from umbod.core.diagnostics import (
    ApplicationFailure, ApplicationFailureKind, NoFailureContext, report_optional_application_failure,
)
from umbod.core.persistence import Database
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.signals import SignalPublisher
from umbod.core.system_settings import SettingsPermissionDenied, SettingsStorageUnavailable
from umbod.portable_runtime import AdminPortableRuntime, create_portable_http_store
from umbod.rest.authentication.deps import get_caller_context, get_verified_access_claims
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.system_settings.dependencies import (
    AdministratorRole,
    SystemSettingsAccess,
    require_settings_administrator,
)

from .diagnostics import get_portable_application_failures

PortableApplicationFailures = Annotated[SignalPublisher[ApplicationFailure], Depends(get_portable_application_failures)]


def canonical_managed_id(connector_id: str) -> UUID:
    try:
        identifier = UUID(connector_id)
    except ValueError:
        raise ManagedConnectorNotFound() from None
    if str(identifier) != connector_id:
        raise ManagedConnectorNotFound()
    return identifier


async def get_portable_catalog_database(
    _administrator: Annotated[AdministratorRole, Depends(require_settings_administrator)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> Database:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except (OSError, PersistenceStartupError):
        raise ManagedCatalogUnavailable() from None
    return runtime.database


PortableCatalogDatabase = Annotated[Database, Depends(get_portable_catalog_database)]


def get_catalog_store(database: PortableCatalogDatabase) -> DatabaseManagedConnectorCatalogStore:
    return DatabaseManagedConnectorCatalogStore(database)


PortableCatalogStore = Annotated[DatabaseManagedConnectorCatalogStore, Depends(get_catalog_store)]


def get_portable_connector_catalog(database: PortableCatalogDatabase) -> PortableConnectorCatalog:
    return PortableConnectorCatalog(get_catalog_store(database))


PortableCatalogAccess = Annotated[
    PortableConnectorCatalog, Depends(get_portable_connector_catalog)
]


def get_portable_target_reader(database: PortableCatalogDatabase) -> PinnedTargetReader:
    return DatabasePinnedPortableSourceReader(database)


PortableTargetInventoryAccess = Annotated[PinnedTargetReader, Depends(get_portable_target_reader)]


def get_portable_http_authentication(
    database: PortableCatalogDatabase,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> DatabasePortableHttpAuthenticationStore:
    return create_portable_http_store(database, factories.connector_ciphers)


PortableHttpAuthenticationAccess = Annotated[
    DatabasePortableHttpAuthenticationStore, Depends(get_portable_http_authentication)
]


def get_portable_connector_deletion(database: PortableCatalogDatabase) -> ManagedConnectorDeletion:
    return DatabaseManagedConnectorDeletion(database)


PortableDeletionAccess = Annotated[ManagedConnectorDeletion, Depends(get_portable_connector_deletion)]


type AdministrationFactory = Callable[[], Awaitable[ManagedPortableAdministration]]


def get_administration_factory(
    catalog: PortableCatalogAccess, pins: PortableTargetInventoryAccess, authentication: PortableHttpAuthenticationAccess,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)], request: Request,
) -> AdministrationFactory:
    return lambda: get_portable_connector_administration(catalog, pins, authentication, factories, request)


PortableAdministrationFactory = Annotated[AdministrationFactory, Depends(get_administration_factory)]


async def get_portable_connector_administration(
    catalog: PortableCatalogAccess,
    pins: PortableTargetInventoryAccess,
    http_authentication: PortableHttpAuthenticationAccess,
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
    request: Request,
) -> ManagedPortableAdministration:
    runtime = getattr(request.state, "admin_portable_runtime", None)
    if not isinstance(runtime, AdminPortableRuntime):
        raise PortableRuntimeUnavailable()
    database = factories.persistence_runtime.database
    return await compose_managed_portable_administration(
        database, runtime, http_authentication,
        catalog=catalog, pins=pins,
        activation=await factories.capability_activation_store.create(),
        supported_deployment=supports_portable_tools(factories.settings.mcp.auth_mode),
    )


@dataclass(frozen=True)
class PortableTarget:
    identifier: UUID
    catalog: PortableConnectorCatalog


async def portable_administration(
    catalog: PortableConnectorCatalog, factories: ConnectorApiDependencyFactories, request: Request,
) -> ManagedPortableAdministration:
    database = factories.persistence_runtime.database
    return await get_portable_connector_administration(
        catalog, get_portable_target_reader(database), get_portable_http_authentication(database, factories),
        factories, request,
    )


async def portable_target(
    connector_id: str, request: Request, config: AppConfig, factories: ConnectorApiDependencyFactories,
) -> PortableTarget:
    administrator = require_settings_administrator(request, config, get_verified_access_claims(request))
    database = await get_portable_catalog_database(administrator, factories)
    return PortableTarget(canonical_managed_id(connector_id), get_portable_connector_catalog(database))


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
        except (SettingsPermissionDenied, SettingsStorageUnavailable):
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None

    async def _ensure_ready(self) -> None:
        try:
            await self._settings.ensure_ready()
        except SettingsStorageUnavailable:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None


def get_portable_revision_authoring(_author: PortableApplyAuthor, settings: SystemSettingsAccess) -> PortableRevisionAuthoring:
    return PortableRevisionAuthoring(settings)


PortableRevisionAuthoringAccess = Annotated[PortableRevisionAuthoring, Depends(get_portable_revision_authoring)]


def get_portable_revision_review_store(
    _author: PortableApplyAuthor,
    database: PortableCatalogDatabase,
    http_authentication: PortableHttpAuthenticationAccess,
) -> DatabaseRevisionReviewStore[ApplyPortableRevision, RevisionDependencies]:
    return DatabaseRevisionReviewStore(database, revision_targets(http_authentication))


PortableRevisionStatusAccess = Annotated[RevisionStatusReader, Depends(get_portable_revision_review_store)]
PortableRevisionReviewReader = Annotated[RevisionReviewReader[ApplyPortableRevision, RevisionDependencies], Depends(get_portable_revision_review_store)]


def _portable_revision_runtime(request: Request) -> AdminPortableRuntime:
    runtime = getattr(request.state, "admin_portable_runtime", None)
    if not isinstance(runtime, AdminPortableRuntime):
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
    return runtime


async def _open_revision_inspection(
    database: Database, runtime: AdminPortableRuntime, failures: SignalPublisher[ApplicationFailure],
) -> PortableRevisionInspection:
    try:
        validator = await runtime.draft_validator()
    except DraftValidatorStartupUnavailable as error:
        report_optional_application_failure(
            failures, ApplicationFailureKind.PORTABLE_DRAFT_VALIDATION_STARTUP, error, NoFailureContext(),
        )
    else:
        drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
        validation = PortableDraftValidation(drafts, validator, max_concurrent_validations=1)
        return PortableRevisionInspection(drafts, validation)
    raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)


class DeferredPortableRevisionInspection:
    def __init__(self, database: Database, request: Request, failures: SignalPublisher[ApplicationFailure]) -> None:
        self._database = database
        self._request = request
        self._failures = failures

    async def check_exact_pair(
        self, author: AdministratorDraftAuthor, draft_id: UUID, baseline_revision_id: UUID, candidate_revision_id: UUID,
    ) -> CheckedRevisionPair | RevisionInspectionFailure:
        inspection = await _open_revision_inspection(self._database, _portable_revision_runtime(self._request), self._failures)
        return await inspection.check_exact_pair(author, draft_id, baseline_revision_id, candidate_revision_id)


def get_portable_revision_review(
    request: Request,
    authoring: PortableRevisionAuthoringAccess,
    database: PortableCatalogDatabase,
    store: PortableRevisionReviewReader,
    failures: PortableApplicationFailures,
) -> PortableRevisionReview[ApplyPortableRevision, RevisionDependencies]:
    return PortableRevisionReview(store, DeferredPortableRevisionInspection(database, request, failures), authoring.enabled)


PortableRevisionReviewAccess = Annotated[PortableRevisionReview[ApplyPortableRevision, RevisionDependencies], Depends(get_portable_revision_review)]


async def get_portable_revision_application(
    request: Request,
    authoring: PortableRevisionAuthoringAccess,
    database: PortableCatalogDatabase,
    http_authentication: PortableHttpAuthenticationAccess,
    failures: PortableApplicationFailures,
) -> PortableRevisionApplication[ApplyPortableRevision, RevisionDependencies]:
    if not await authoring.enabled():
        raise RevisionApplyError(RevisionApplyErrorCode.DRAFTS_DISABLED)
    runtime = _portable_revision_runtime(request)
    return PortableRevisionApplication(
        DatabaseRevisionApplicationStore(database, revision_targets(http_authentication)),
        await _open_revision_inspection(database, runtime, failures), runtime,
    )


PortableRevisionApplicationAccess = Annotated[
    PortableRevisionApplication[ApplyPortableRevision, RevisionDependencies], Depends(get_portable_revision_application)
]


def managed_id_from_path(connector_id: str) -> UUID:
    try:
        return UUID(connector_id)
    except ValueError:
        raise ManagedConnectorNotFound() from None
