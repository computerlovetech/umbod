import asyncio
from typing import Literal

import pytest
from anyio import CancelScope
from pydantic import SecretStr

from umbod.core.connectors.openapi.errors import OpenApiPermissionGrantConflict
from umbod.core.connectors.openapi.importing import DefaultOpenApiImportPreparer, InMemoryOpenApiCandidateImporter
from umbod.core.connectors.openapi.management.configuration import OpenApiBearerConfiguration, OpenApiConfigurationStatus
from umbod.core.connectors.openapi.management.models import CreateOpenApiConnector, ImportOpenApiCatalog, OpenApiConnector, OpenApiConnectorCatalog
from umbod.core.connectors.openapi.management.setup import OpenApiConnectorSetupService
from umbod.core.connectors.openapi.management.setup_ports import OpenApiSetupCleanupFailed, SetupOpenApiConnector
from umbod.core.icons import FaviconDiscoveryRequest, FaviconNotFound


class NoFaviconDiscovery:
    async def discover(self, request: FaviconDiscoveryRequest) -> FaviconNotFound:
        return FaviconNotFound()


class InMemorySetupPorts:
    def __init__(self) -> None:
        self.connectors: dict[str, OpenApiConnector] = {}
        self.catalogs: dict[str, OpenApiConnectorCatalog] = {}
        self.credentials: dict[str, OpenApiBearerConfiguration] = {}
        self.import_conflicts = False
        self.pause_at: set[str] = set()
        self.failures: dict[str, BaseException] = {}
        self.started = {step: asyncio.Event() for step in ("create", "import", "configure", "clear", "delete")}
        self.resume = {step: asyncio.Event() for step in self.started}

    async def create_connector(self, request: CreateOpenApiConnector) -> OpenApiConnector:
        connector = OpenApiConnector(
            **request.model_dump(), connector_id="new-connector", created_at="now", updated_at="now",
        )
        self.connectors[connector.connector_id] = connector
        await self._checkpoint("create")
        return connector

    async def import_catalog(
        self, request: ImportOpenApiCatalog
    ) -> OpenApiConnectorCatalog | OpenApiPermissionGrantConflict:
        if self.import_conflicts:
            await self._checkpoint("import")
            return OpenApiPermissionGrantConflict(
                connector_id=request.connector_id,
                removed_operation_ids=("listItems",),
                affected_group_ids=("readers",),
            )
        catalog = OpenApiConnectorCatalog(
            connector_id=request.connector_id, catalog_id="new-catalog", source_document=request.source_document,
            candidate=request.candidate, approved_hosts=request.approved_hosts, selected_server_url="https://api.example.test",
            operation_ids=("listItems",), imported_at="now",
        )
        self.catalogs[request.connector_id] = catalog
        await self._checkpoint("import")
        return catalog

    async def get_connector(self, connector_id: str) -> OpenApiConnector:
        return self.connectors[connector_id]

    async def delete_connector(self, connector_id: str) -> None:
        await self._checkpoint("delete")
        self.catalogs.pop(connector_id, None)
        self.connectors.pop(connector_id, None)

    async def status(self, connector_id: str) -> OpenApiConfigurationStatus:
        configured = connector_id in self.credentials
        return OpenApiConfigurationStatus(configured=configured, authentication_type="bearer" if configured else "none")

    async def resolve(self, connector_id: str) -> OpenApiBearerConfiguration | None:
        return self.credentials.get(connector_id)

    async def configure(self, connector_id: str, bearer_token: SecretStr) -> OpenApiConfigurationStatus:
        self.credentials[connector_id] = OpenApiBearerConfiguration(bearer_token=bearer_token)
        await self._checkpoint("configure")
        return await self.status(connector_id)

    async def clear(self, connector_id: str) -> OpenApiConfigurationStatus:
        await self._checkpoint("clear")
        self.credentials.pop(connector_id, None)
        return await self.status(connector_id)

    async def _checkpoint(self, step: str) -> None:
        self.started[step].set()
        if step in self.pause_at:
            await self.resume[step].wait()
        if step in self.failures:
            raise self.failures[step]


class SelfCancellingCredentialClear(InMemorySetupPorts):
    async def clear(self, connector_id: str) -> OpenApiConfigurationStatus:
        await self._checkpoint("clear")
        task = asyncio.current_task()
        assert task is not None
        task.cancel("private-token")
        await asyncio.sleep(0)
        return await self.status(connector_id)


class UnexpectedCredentialClearError(Exception):
    pass


@pytest.fixture
def setup_request() -> SetupOpenApiConnector:
    return SetupOpenApiConnector(
        display_name="Example", tool_name_prefix="example", capability_description="Manage example resources",
        document={
            "openapi": "3.1.0", "info": {"title": "Example", "version": "1"},
            "servers": [{"url": "https://api.example.test"}],
            "paths": {"/items": {"get": {"operationId": "listItems", "responses": {"200": {"description": "ok"}}}}},
        },
        approved_hosts=("api.example.test",), authentication_type="bearer", bearer_token=SecretStr("private-token"),
    )


def setup_service(ports: InMemorySetupPorts) -> OpenApiConnectorSetupService:
    return OpenApiConnectorSetupService(
        ports, InMemoryOpenApiCandidateImporter(), DefaultOpenApiImportPreparer(), ports, NoFaviconDiscovery(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["create", "import", "configure"])
async def test_cancellation_after_a_write_finishes_compensation_before_propagating(
    setup_request: SetupOpenApiConnector, step: Literal["create", "import", "configure"],
) -> None:
    ports = InMemorySetupPorts()
    ports.pause_at.update((step, "clear", "delete"))
    task = asyncio.create_task(setup_service(ports).setup(setup_request))

    async with asyncio.timeout(2):
        await ports.started[step].wait()
        task.cancel("original cancellation")
        if step == "create":
            ports.resume[step].set()
        await ports.started["clear"].wait()
        delete_started_before_clear_completed = ports.started["delete"].is_set()
        task.cancel("second cancellation")
        ports.resume["clear"].set()
        ports.resume["delete"].set()
        with pytest.raises(asyncio.CancelledError, match="original cancellation"):
            await task

    assert task.cancelled()
    assert not delete_started_before_clear_completed
    assert ports.credentials == ports.catalogs == ports.connectors == {}


@pytest.mark.asyncio
async def test_scoped_cancellation_while_creation_is_shielded_does_not_import_catalog(
    setup_request: SetupOpenApiConnector,
) -> None:
    ports = InMemorySetupPorts()
    ports.pause_at.add("create")
    scope_ready: asyncio.Future[CancelScope] = asyncio.get_running_loop().create_future()

    async def setup_in_scope() -> bool:
        with CancelScope() as scope:
            scope_ready.set_result(scope)
            await setup_service(ports).setup(setup_request)
        return scope.cancelled_caught

    async with asyncio.timeout(2):
        task = asyncio.create_task(setup_in_scope())
        scope = await scope_ready
        await ports.started["create"].wait()
        scope.cancel()
        ports.resume["create"].set()
        assert await task

    assert not ports.started["import"].is_set()
    assert ports.connectors == {}


@pytest.mark.asyncio
async def test_scoped_cancellation_during_failed_setup_rollback_preserves_original_failure(
    setup_request: SetupOpenApiConnector,
) -> None:
    ports = InMemorySetupPorts()
    primary = RuntimeError("configuration failed")
    ports.failures["configure"] = primary
    ports.pause_at.add("clear")

    async def cancel_during_rollback(scope: CancelScope) -> None:
        await ports.started["clear"].wait()
        scope.cancel()
        ports.resume["clear"].set()

    async with asyncio.timeout(2):
        with CancelScope() as scope:
            canceller = asyncio.create_task(cancel_during_rollback(scope))
            with pytest.raises(asyncio.CancelledError) as captured:
                await setup_service(ports).setup(setup_request)
        await canceller

    assert captured.value.__cause__ is primary
    assert ports.connectors == ports.catalogs == ports.credentials == {}


@pytest.mark.asyncio
async def test_unexpected_import_failure_propagates_unchanged_after_compensation(
    setup_request: SetupOpenApiConnector,
) -> None:
    ports = InMemorySetupPorts()
    failure = ValueError("details of an unconfirmed catalog import")
    ports.failures["import"] = failure

    with pytest.raises(ValueError, match=r"^details of an unconfirmed catalog import$") as captured:
        await setup_service(ports).setup(setup_request)

    assert captured.value is failure
    assert ports.credentials == ports.catalogs == ports.connectors == {}


@pytest.mark.asyncio
async def test_import_conflict_is_returned_after_credentials_and_connector_are_removed(
    setup_request: SetupOpenApiConnector,
) -> None:
    ports = InMemorySetupPorts()
    ports.import_conflicts = True

    outcome = await setup_service(ports).setup(setup_request)

    assert outcome == OpenApiPermissionGrantConflict(
        connector_id="new-connector",
        removed_operation_ids=("listItems",),
        affected_group_ids=("readers",),
    )
    assert ports.started["clear"].is_set()
    assert not ports.started["configure"].is_set()
    assert ports.credentials == ports.catalogs == ports.connectors == {}


@pytest.mark.asyncio
async def test_import_conflict_with_failed_compensation_reports_cleanup_failure(
    setup_request: SetupOpenApiConnector,
) -> None:
    ports = InMemorySetupPorts()
    ports.import_conflicts = True
    ports.failures["delete"] = RuntimeError("private-document")

    with pytest.raises(OpenApiSetupCleanupFailed) as captured:
        await setup_service(ports).setup(setup_request)

    assert captured.value.connector_id == "new-connector"
    assert captured.value.__cause__ is None
    assert captured.value.__notes__ == [
        "Could not delete connector (RuntimeError)",
        "Active permission grants prevent removing OpenAPI operations",
    ]
    assert ports.started["clear"].is_set()


@pytest.mark.asyncio
async def test_cancellation_during_conflict_compensation_takes_precedence_after_cleanup(
    setup_request: SetupOpenApiConnector,
) -> None:
    ports = InMemorySetupPorts()
    ports.import_conflicts = True
    ports.pause_at.add("clear")
    task = asyncio.create_task(setup_service(ports).setup(setup_request))

    async with asyncio.timeout(2):
        await ports.started["clear"].wait()
        task.cancel("caller cancellation")
        ports.resume["clear"].set()
        with pytest.raises(asyncio.CancelledError, match="caller cancellation") as captured:
            await task

    assert task.cancelled()
    assert captured.value.__cause__ is None
    assert captured.value.__notes__ == ["Active permission grants prevent removing OpenAPI operations"]
    assert ports.credentials == ports.catalogs == ports.connectors == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("clear_failure_type", [OSError, UnexpectedCredentialClearError, asyncio.CancelledError])
async def test_both_cleanup_failures_are_retained_without_secondary_error_messages(
    setup_request: SetupOpenApiConnector, clear_failure_type: type[BaseException],
) -> None:
    ports = InMemorySetupPorts()
    primary = RuntimeError("initial write failure")
    ports.failures.update(configure=primary, clear=clear_failure_type("private-token"), delete=RuntimeError("private-document"))

    with pytest.raises(OpenApiSetupCleanupFailed) as captured:
        await setup_service(ports).setup(setup_request)

    assert captured.value.__cause__ is primary
    assert captured.value.connector_id == "new-connector"
    assert captured.value.__notes__ == [
        f"Could not clear credentials ({clear_failure_type.__name__})", "Could not delete connector (RuntimeError)",
    ]


@pytest.mark.asyncio
async def test_caller_cancellation_during_rollback_takes_precedence_over_cleanup_task_cancellation(
    setup_request: SetupOpenApiConnector,
) -> None:
    ports = SelfCancellingCredentialClear()
    primary = RuntimeError("initial write failure")
    ports.failures["configure"] = primary
    ports.pause_at.add("clear")
    task = asyncio.create_task(setup_service(ports).setup(setup_request))

    async with asyncio.timeout(2):
        await ports.started["clear"].wait()
        task.cancel("caller cancellation")
        ports.resume["clear"].set()
        with pytest.raises(asyncio.CancelledError) as captured:
            await task

    assert captured.value.args == ("caller cancellation",)
    assert captured.value.__cause__ is primary
    assert captured.value.__notes__ == [
        "OpenAPI setup cleanup failed for connector new-connector", "Could not clear credentials (CancelledError)",
    ]
    assert ports.catalogs == ports.connectors == {}


@pytest.mark.asyncio
async def test_caller_cancellation_retains_sanitized_cleanup_failure_evidence(setup_request: SetupOpenApiConnector) -> None:
    ports = InMemorySetupPorts()
    ports.pause_at.add("configure")
    ports.failures["clear"] = RuntimeError("private-token")
    task = asyncio.create_task(setup_service(ports).setup(setup_request))

    async with asyncio.timeout(2):
        await ports.started["configure"].wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as captured:
            await task

    assert task.cancelled()
    assert captured.value.__notes__ == [
        "OpenAPI setup cleanup failed for connector new-connector", "Could not clear credentials (RuntimeError)",
    ]
    assert ports.catalogs == ports.connectors == {}
