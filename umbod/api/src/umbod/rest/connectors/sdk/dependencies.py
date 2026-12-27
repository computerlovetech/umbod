from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request

from umbod.config import AppConfig
from umbod.config.identity_policy import local_development_identity_enabled
from umbod.core.callers import CallerContext
from umbod.core.connectors.sdk.draft_validation import SdkDraftValidation
from umbod.core.connectors.sdk.draft_validation.ports import DraftValidatorStartupUnavailable
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthorRequired, SdkConnectorDrafts, require_draft_author,
)

from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision, RevisionDependencies
from umbod.core.connectors.sdk.managed.administration import (
    ManagedSdkAdministration,
    SdkRuntimeUnavailable,
)
from umbod.core.connectors.sdk.managed.catalog import SdkConnectorCatalog
from umbod.core.connectors.sdk.managed.catalog_store import (
    DatabaseManagedConnectorCatalogStore,
)
from umbod.core.connectors.sdk.managed.exposure import supports_sdk_capabilities
from umbod.core.connectors.sdk.managed.factory import compose_managed_sdk_administration
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.pinned_source import (
    DatabasePinnedSdkSourceReader, PinnedTargetReader,
)
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.sdk.managed.revision_application import (
    SdkRevisionApplication, RevisionApplyError, RevisionApplyErrorCode,
)
from umbod.core.connectors.sdk.managed.http_revision_store import revision_targets
from umbod.core.connectors.sdk.managed.revision_application_store import (
    DatabaseRevisionApplicationStore, DatabaseRevisionReviewStore,
)
from umbod.core.connectors.sdk.managed.revision_inspection import (
    CheckedRevisionPair, SdkRevisionInspection, RevisionInspectionFailure, managed_revision_inspection,
)
from umbod.core.connectors.sdk.managed.revision_review import SdkRevisionReview, RevisionReviewReader, RevisionStatusReader
from umbod.core.diagnostics import (
    ApplicationFailure, ApplicationFailureKind, NoFailureContext, report_optional_application_failure,
)
from umbod.core.persistence import Database
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.signals import SignalPublisher
from umbod.core.system_settings import SettingsPermissionDenied, SettingsStorageUnavailable
from umbod.sdk_runtime import AdminSdkRuntime, create_sdk_http_store
from umbod.rest.authentication.deps import get_caller_context, get_verified_access_claims
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.system_settings.dependencies import (
    AdministratorRole,
    SystemSettingsAccess,
    require_settings_administrator,
)

from .diagnostics import get_sdk_application_failures

SdkApplicationFailures = Annotated[SignalPublisher[ApplicationFailure], Depends(get_sdk_application_failures)]


def canonical_managed_id(connector_id: str) -> UUID:
    try:
        identifier = UUID(connector_id)
    except ValueError:
        raise ManagedConnectorNotFound() from None
    if str(identifier) != connector_id:
        raise ManagedConnectorNotFound()
    return identifier


async def get_sdk_catalog_database(
    _administrator: Annotated[AdministratorRole, Depends(require_settings_administrator)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> Database:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except (OSError, PersistenceStartupError):
        raise ManagedCatalogUnavailable() from None
    return runtime.database


SdkCatalogDatabase = Annotated[Database, Depends(get_sdk_catalog_database)]


def get_catalog_store(database: SdkCatalogDatabase) -> DatabaseManagedConnectorCatalogStore:
    return DatabaseManagedConnectorCatalogStore(database)


SdkCatalogStore = Annotated[DatabaseManagedConnectorCatalogStore, Depends(get_catalog_store)]


def get_sdk_connector_catalog(database: SdkCatalogDatabase) -> SdkConnectorCatalog:
    return SdkConnectorCatalog(get_catalog_store(database))


SdkCatalogAccess = Annotated[
    SdkConnectorCatalog, Depends(get_sdk_connector_catalog)
]


def get_sdk_target_reader(database: SdkCatalogDatabase) -> PinnedTargetReader:
    return DatabasePinnedSdkSourceReader(database)


SdkTargetInventoryAccess = Annotated[PinnedTargetReader, Depends(get_sdk_target_reader)]


def get_sdk_http_authentication(
    database: SdkCatalogDatabase,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> DatabaseSdkHttpAuthenticationStore:
    return create_sdk_http_store(database, factories.connector_ciphers)


SdkHttpAuthenticationAccess = Annotated[
    DatabaseSdkHttpAuthenticationStore, Depends(get_sdk_http_authentication)
]


type AdministrationFactory = Callable[[], Awaitable[ManagedSdkAdministration]]


def get_administration_factory(
    catalog: SdkCatalogAccess, pins: SdkTargetInventoryAccess, authentication: SdkHttpAuthenticationAccess,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)], request: Request,
) -> AdministrationFactory:
    return lambda: get_sdk_connector_administration(catalog, pins, authentication, factories, request)


SdkAdministrationFactory = Annotated[AdministrationFactory, Depends(get_administration_factory)]


async def get_sdk_connector_administration(
    catalog: SdkCatalogAccess,
    pins: SdkTargetInventoryAccess,
    http_authentication: SdkHttpAuthenticationAccess,
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
    request: Request,
) -> ManagedSdkAdministration:
    runtime = getattr(request.state, "admin_sdk_runtime", None)
    if not isinstance(runtime, AdminSdkRuntime):
        raise SdkRuntimeUnavailable()
    database = factories.persistence_runtime.database
    return await compose_managed_sdk_administration(
        database, runtime, http_authentication,
        catalog=catalog, pins=pins,
        activation=await factories.capability_activation_store.create(),
        supported_deployment=supports_sdk_capabilities(factories.settings.mcp.auth_mode),
    )


@dataclass(frozen=True)
class SdkTarget:
    identifier: UUID
    catalog: SdkConnectorCatalog


async def sdk_administration(
    catalog: SdkConnectorCatalog, factories: ConnectorApiDependencyFactories, request: Request,
) -> ManagedSdkAdministration:
    database = factories.persistence_runtime.database
    return await get_sdk_connector_administration(
        catalog, get_sdk_target_reader(database), get_sdk_http_authentication(database, factories),
        factories, request,
    )


async def sdk_target(
    connector_id: str, request: Request, config: AppConfig, factories: ConnectorApiDependencyFactories,
) -> SdkTarget:
    administrator = require_settings_administrator(request, config, get_verified_access_claims(request))
    database = await get_sdk_catalog_database(administrator, factories)
    return SdkTarget(canonical_managed_id(connector_id), get_sdk_connector_catalog(database))


SdkAdministrationAccess = Annotated[
    ManagedSdkAdministration, Depends(get_sdk_connector_administration)
]


def require_sdk_apply_author(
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


SdkApplyAuthor = Annotated[AdministratorDraftAuthor, Depends(require_sdk_apply_author)]


class SdkRevisionAuthoring:
    def __init__(self, settings: SystemSettingsAccess) -> None:
        self._settings = settings

    async def enabled(self) -> bool:
        await self._ensure_ready()
        try:
            return await self._settings.service.get_sdk_connectors_enabled(self._settings.actor)
        except (SettingsPermissionDenied, SettingsStorageUnavailable):
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None

    async def _ensure_ready(self) -> None:
        try:
            await self._settings.ensure_ready()
        except SettingsStorageUnavailable:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None


def get_sdk_revision_authoring(_author: SdkApplyAuthor, settings: SystemSettingsAccess) -> SdkRevisionAuthoring:
    return SdkRevisionAuthoring(settings)


SdkRevisionAuthoringAccess = Annotated[SdkRevisionAuthoring, Depends(get_sdk_revision_authoring)]


def get_sdk_revision_review_store(
    _author: SdkApplyAuthor,
    database: SdkCatalogDatabase,
    http_authentication: SdkHttpAuthenticationAccess,
) -> DatabaseRevisionReviewStore[ApplySdkRevision, RevisionDependencies]:
    return DatabaseRevisionReviewStore(database, revision_targets(http_authentication))


SdkRevisionStatusAccess = Annotated[RevisionStatusReader, Depends(get_sdk_revision_review_store)]
SdkRevisionReviewReader = Annotated[RevisionReviewReader[ApplySdkRevision, RevisionDependencies], Depends(get_sdk_revision_review_store)]


def _sdk_revision_runtime(request: Request) -> AdminSdkRuntime:
    runtime = getattr(request.state, "admin_sdk_runtime", None)
    if not isinstance(runtime, AdminSdkRuntime):
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
    return runtime


async def _open_revision_inspection(
    database: Database, runtime: AdminSdkRuntime, failures: SignalPublisher[ApplicationFailure],
) -> SdkRevisionInspection:
    try:
        validator = await runtime.draft_validator()
    except DraftValidatorStartupUnavailable as error:
        report_optional_application_failure(
            failures, ApplicationFailureKind.SDK_DRAFT_VALIDATION_STARTUP, error, NoFailureContext(),
        )
    else:
        drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
        validation = SdkDraftValidation(drafts, validator, max_concurrent_validations=1)
        return managed_revision_inspection(database, validation)
    raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)


class DeferredSdkRevisionInspection:
    def __init__(self, database: Database, request: Request, failures: SignalPublisher[ApplicationFailure]) -> None:
        self._database = database
        self._request = request
        self._failures = failures

    async def check_exact_pair(
        self, author: AdministratorDraftAuthor, draft_id: UUID, baseline_revision_id: UUID, candidate_revision_id: UUID,
    ) -> CheckedRevisionPair | RevisionInspectionFailure:
        inspection = await _open_revision_inspection(self._database, _sdk_revision_runtime(self._request), self._failures)
        return await inspection.check_exact_pair(author, draft_id, baseline_revision_id, candidate_revision_id)


def get_sdk_revision_review(
    request: Request,
    authoring: SdkRevisionAuthoringAccess,
    database: SdkCatalogDatabase,
    store: SdkRevisionReviewReader,
    failures: SdkApplicationFailures,
) -> SdkRevisionReview[ApplySdkRevision, RevisionDependencies]:
    return SdkRevisionReview(store, DeferredSdkRevisionInspection(database, request, failures), authoring.enabled)


SdkRevisionReviewAccess = Annotated[SdkRevisionReview[ApplySdkRevision, RevisionDependencies], Depends(get_sdk_revision_review)]


async def get_sdk_revision_application(
    request: Request,
    connector_id: str,
    status: SdkRevisionStatusAccess,
    authoring: SdkRevisionAuthoringAccess,
    database: SdkCatalogDatabase,
    http_authentication: SdkHttpAuthenticationAccess,
    failures: SdkApplicationFailures,
) -> SdkRevisionApplication[ApplySdkRevision, RevisionDependencies]:
    if not await authoring.enabled():
        evidence = await status.read_status(managed_id_from_path(connector_id), authoring_enabled=False)
        if not evidence.revision_enabled:
            raise RevisionApplyError(RevisionApplyErrorCode.DRAFTS_DISABLED)
    runtime = _sdk_revision_runtime(request)
    return SdkRevisionApplication(
        DatabaseRevisionApplicationStore(database, revision_targets(http_authentication)),
        await _open_revision_inspection(database, runtime, failures), runtime,
    )


SdkRevisionApplicationAccess = Annotated[
    SdkRevisionApplication[ApplySdkRevision, RevisionDependencies], Depends(get_sdk_revision_application)
]


def managed_id_from_path(connector_id: str) -> UUID:
    try:
        return UUID(connector_id)
    except ValueError:
        raise ManagedConnectorNotFound() from None
