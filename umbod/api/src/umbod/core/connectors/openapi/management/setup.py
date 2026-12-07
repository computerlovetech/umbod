import asyncio
from collections.abc import Awaitable, Callable

from anyio.lowlevel import checkpoint_if_cancelled
from pydantic import ValidationError

from umbod.async_lifecycle import complete_cleanup
from umbod.core.connectors.openapi.errors import (
    OpenApiCandidateRejected,
    OpenApiImportPreparationRejected,
    OpenApiPermissionGrantConflict,
)
from umbod.core.connectors.openapi.importing import OpenApiCandidateImporter, OpenApiImportPreparer
from umbod.core.connectors.openapi.management.configuration import OpenApiBearerConfiguration, OpenApiConfigurationPort
from umbod.core.connectors.openapi.management.models import CreateOpenApiConnector, ImportOpenApiCatalog, OpenApiConnector
from umbod.core.connectors.openapi.management.setup_ports import (
    OpenApiSetupCleanupFailed,
    OpenApiSetupInvalidRequest,
    OpenApiSetupResult,
    OpenApiSetupManagementPort,
    SetupOpenApiConnector,
)
from umbod.core.icons import FaviconDiscovery, FaviconDiscoveryRequest, FaviconFound


_PERMISSION_CONFLICT_NOTE = "Active permission grants prevent removing OpenAPI operations"


class OpenApiConnectorSetupService:
    def __init__(
        self, management: OpenApiSetupManagementPort, importer: OpenApiCandidateImporter,
        preparer: OpenApiImportPreparer, configuration: OpenApiConfigurationPort,
        discovery: FaviconDiscovery,
    ) -> None:
        self._management = management
        self._importer = importer
        self._preparer = preparer
        self._configuration = configuration
        self._discovery = discovery

    async def setup(self, request: SetupOpenApiConnector) -> OpenApiSetupResult:
        preparation = await self._prepare(request)
        if isinstance(preparation, (OpenApiCandidateRejected, OpenApiSetupInvalidRequest)):
            return preparation
        import_request, creation_request = preparation
        return await self._persist(request, import_request, creation_request)

    async def _prepare(
        self, request: SetupOpenApiConnector,
    ) -> tuple[ImportOpenApiCatalog, CreateOpenApiConnector] | OpenApiCandidateRejected | OpenApiSetupInvalidRequest:
        if not request.display_name.strip():
            return OpenApiSetupInvalidRequest("blank_display_name")
        if request.authentication_type == "bearer":
            try:
                OpenApiBearerConfiguration(bearer_token=request.bearer_token)
            except ValidationError:
                return OpenApiSetupInvalidRequest("invalid_bearer_token")
        candidate = self._importer.import_candidate(request.document)
        if isinstance(candidate, OpenApiCandidateRejected):
            return candidate
        import_request = ImportOpenApiCatalog(
            connector_id="pending-setup", source_document=request.document,
            candidate=candidate, approved_hosts=request.approved_hosts,
        )
        try:
            prepared = self._preparer.prepare(import_request)
        except OpenApiImportPreparationRejected:
            return OpenApiSetupInvalidRequest("import_preparation_rejected")
        discovery_result = await self._discovery.discover(FaviconDiscoveryRequest(
            endpoint_url=prepared.selected_server_url, advertised_icons=(),
        ))
        creation_request = CreateOpenApiConnector(
            display_name=request.display_name, tool_name_prefix=request.tool_name_prefix,
            capability_description=request.capability_description,
            icon_url=discovery_result.icon.url if isinstance(discovery_result, FaviconFound) else "",
        )
        return import_request, creation_request

    async def _persist(
        self, request: SetupOpenApiConnector, import_request: ImportOpenApiCatalog,
        creation_request: CreateOpenApiConnector,
    ) -> OpenApiConnector | OpenApiPermissionGrantConflict:
        creation = asyncio.create_task(self._management.create_connector(creation_request))

        async def wait_for_creation() -> None:
            await asyncio.wait((creation,))

        try:
            await complete_cleanup(wait_for_creation())
            await checkpoint_if_cancelled()
            connector_id = creation.result().connector_id
            outcome = await self._management.import_catalog(
                import_request.model_copy(update={"connector_id": connector_id})
            )
            if not isinstance(outcome, OpenApiPermissionGrantConflict):
                return await self._finish_setup(request, connector_id)
        except BaseException as error:
            if not creation.cancelled():
                creation_failure = creation.exception()
                if creation_failure is None:
                    await self._compensate(creation.result().connector_id, error)
                elif creation_failure is not error:
                    error.add_note(f"OpenAPI connector creation failed ({type(creation_failure).__name__})")
            raise

        await self._compensate(connector_id, outcome)
        return outcome

    async def _finish_setup(
        self, request: SetupOpenApiConnector, connector_id: str,
    ) -> OpenApiConnector:
        if request.authentication_type == "none":
            await self._configuration.clear(connector_id)
        else:
            await self._configuration.configure(connector_id, request.bearer_token)
        connector = await self._management.get_connector(connector_id)
        await checkpoint_if_cancelled()
        return connector

    async def _compensate(
        self, connector_id: str, primary: BaseException | OpenApiPermissionGrantConflict,
    ) -> None:
        failures: list[str] = []

        async def clean_up() -> None:
            await _attempt_cleanup("clear credentials", self._configuration.clear, connector_id, failures)
            await _attempt_cleanup("delete connector", self._management.delete_connector, connector_id, failures)

        try:
            await complete_cleanup(clean_up())
            await checkpoint_if_cancelled()
        except asyncio.CancelledError as cancellation:
            if isinstance(primary, OpenApiPermissionGrantConflict):
                cancellation.add_note(_PERMISSION_CONFLICT_NOTE)
                _note_cleanup_failures(cancellation, connector_id, failures)
                raise
            if isinstance(primary, Exception):
                _note_cleanup_failures(cancellation, connector_id, failures)
                raise cancellation from primary
        if not failures:
            return
        if isinstance(primary, BaseException) and not isinstance(primary, Exception):
            _note_cleanup_failures(primary, connector_id, failures)
            return
        cleanup_failure = OpenApiSetupCleanupFailed(connector_id)
        for failure in failures:
            cleanup_failure.add_note(failure)
        if isinstance(primary, OpenApiPermissionGrantConflict):
            cleanup_failure.add_note(_PERMISSION_CONFLICT_NOTE)
            raise cleanup_failure from None
        raise cleanup_failure from primary


async def _attempt_cleanup(
    operation: str, attempt: Callable[[str], Awaitable[object]], connector_id: str, failures: list[str],
) -> None:
    try:
        await attempt(connector_id)
    except (Exception, asyncio.CancelledError) as error:
        failures.append(f"Could not {operation} ({type(error).__name__})")


def _note_cleanup_failures(error: BaseException, connector_id: str, failures: list[str]) -> None:
    if failures:
        error.add_note(f"OpenAPI setup cleanup failed for connector {connector_id}")
        for failure in failures:
            error.add_note(failure)
