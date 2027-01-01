from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.downstream_mcp_aggregates import command as aggregate_command, database_harness
from umbod.core.capabilities.tools.names import PublicToolNameValidator
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_mcp.connection import StaticBearerConnectionConfiguration
from umbod.core.connectors.downstream_mcp.management import (
    DownstreamConnectorPreparation,
    DownstreamConnectorUnitOfWork,
    DownstreamConnectorUnitOfWorkService,
    DownstreamConnectorUpdater,
)
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    KeepCatalog,
    KeepCredential,
    KeepHealth,
    PreserveActivation,
    PreservePublication,
    ReconcileActivation,
    ReplaceCatalog,
    ReplaceCredential,
    ReplaceHealth,
    UnpublishConnector,
)
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    OAuthConnectorDefinition,
    StaticBearerConnectorDefinition,
    StaticBearerCredentialState,
)
from umbod.core.connectors.downstream_mcp.probe import (
    DiscoveredCapabilities, DownstreamConnectorValidationError, ProbeCapabilities, ProbeFailed, ProbeFailureCode, ProbeResult,
)
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, PendingDownstreamUpdate, RegisteredDownstreamSetup,
    DownstreamSetupConflict, DownstreamSetupService, PendingDownstreamSetup, PrepareDownstreamSetup, ReprepareDownstreamSetup,
)
from umbod.core.connectors.downstream_mcp.setup.authentication import StaticAuthentication
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup
from tests.umbod.core.connectors.downstream_mcp.test_phase_two_handlers import (
    create_configured,
    standard_service,
)


def updater(work: DownstreamConnectorUnitOfWork, probe: AsyncMock) -> DownstreamConnectorUpdater:
    service, _, credentials, _, _, publishing, _ = standard_service()
    return DownstreamConnectorUpdater(
        credentials,
        publishing,
        work,
        DownstreamConnectorPreparation(probe),
        service.queries,
        PublicToolNameValidator(),
    )


STATIC = StaticBearerConnectorDefinition(
    connector_id="alpha", display_name="Alpha", endpoint_url="https://example.test/mcp"
)
OAUTH = OAuthConnectorDefinition(
    connector_id="alpha", display_name="Alpha", endpoint_url=STATIC.endpoint_url
)


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [STATIC, OAUTH])
async def test_setup_prefix_change_preserves_connection_without_probe(current: ConnectorDefinition) -> None:
    work = AsyncMock(spec=DownstreamConnectorUnitOfWork)
    work.configuration_generation.return_value = 4
    probe = AsyncMock()
    setup_id = uuid4()
    candidate = current.model_copy(update={"tool_name_prefix": "Beta"})

    result = await updater(work, probe).update(current, candidate, "", setup_id=setup_id, review_version=0)

    assert result == candidate
    probe.probe.assert_not_awaited()
    work.replace.assert_awaited_once()
    command = work.replace.await_args.args[0]
    assert command.setup_id == setup_id
    assert command.definition == candidate
    assert command.credential == KeepCredential()
    assert command.catalog == KeepCatalog()
    assert command.health == KeepHealth()
    assert command.activation == PreserveActivation()
    assert command.publication == PreservePublication()


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"endpoint_url": "https://other.test/mcp"}, {"endpoint_url": "https://example.test/other"},
    {"header_type": "basic"}, {"header_type": "custom", "custom_header_name": "X-Token"},
])
async def test_setup_requires_new_token_before_probing_changed_destination(changes: dict[str, str]) -> None:
    work = AsyncMock(spec=DownstreamConnectorUnitOfWork)
    probe = AsyncMock()
    with pytest.raises(ValueError, match="bearer token is required"):
        await updater(work, probe).update(STATIC, STATIC.model_copy(update=changes), "", setup_id=uuid4(), review_version=0)
    work.replace.assert_not_awaited()
    probe.probe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes, message",
    [({"public_path": "/invalid"}, "public_path"), ({"authorization_mode": "personal"}, "Personal OAuth")],
)
async def test_setup_edit_rejects_invalid_metadata_and_personal_oauth(
    changes: dict[str, str], message: str
) -> None:
    work = AsyncMock(spec=DownstreamConnectorUnitOfWork)
    probe = AsyncMock()
    with pytest.raises(ValueError, match=message):
        await updater(work, probe).update(OAUTH, OAUTH.model_copy(update=changes), "", setup_id=uuid4(), review_version=0)
    work.replace.assert_not_awaited()
    probe.probe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", [STATIC.endpoint_url, "https://other.test/mcp"])
async def test_setup_token_rotation_prepares_replacement_and_unpublishes(endpoint: str) -> None:
    work = AsyncMock(spec=DownstreamConnectorUnitOfWork)
    probe = AsyncMock()
    setup_id = uuid4()

    work.configuration_generation.return_value = 4
    work.setup_generation.return_value = 4
    probe.probe.return_value = ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=endpoint)
    candidate = STATIC.model_copy(update={"endpoint_url": endpoint})
    await updater(work, probe).update(STATIC, candidate, "fresh", setup_id=setup_id, review_version=0)

    probe.probe.assert_awaited_once()
    configuration = probe.probe.await_args.args[0]
    assert configuration.endpoint_url == endpoint
    assert configuration.bearer_token.get_secret_value() == "fresh"
    command = work.replace.await_args.args[0]
    assert command.expected_generation == 4
    assert command.setup_id == setup_id
    assert command.definition == candidate
    assert command.credential == ReplaceCredential(
        credential=StaticBearerCredentialState(connector_id="alpha", bearer_token="fresh")
    )
    assert isinstance(command.catalog, ReplaceCatalog)
    assert isinstance(command.health, ReplaceHealth)
    assert command.health.health.checked_at == command.catalog.snapshot.discovered_at
    assert command.activation == ReconcileActivation(operation_names=())
    assert command.publication == UnpublishConnector()


@pytest.mark.asyncio
async def test_detached_store_rejects_setup_edit_without_writing() -> None:
    service, *_ = standard_service()
    await create_configured(service)
    current = await service.get("alpha")
    candidate = current.model_copy(update={"display_name": "Renamed"})
    with pytest.raises(DownstreamSetupConflict):
        await service.updater.update(current, candidate, "", setup_id=uuid4(), review_version=0)
    assert await service.get("alpha") == current


@pytest.mark.asyncio
@pytest.mark.parametrize("race", ["expire", "cancel", "reprepare"])
async def test_guard_rejects_stale_review_before_probe_and_changed_review_after_probe(race: str) -> None:
    runtime = await prepared_inmemory_runtime()
    now = utc_now()
    phases: list[str] = []
    work = DownstreamConnectorUnitOfWorkService(
        runtime.database, AuthenticatedTextCipher("unit-of-work-secret"), phases.append, lambda: now,
    )
    setup = DownstreamSetupService(runtime.database, clock=lambda: now)
    try:
        initial = aggregate_command()
        await work.create(initial)
        phases.clear()
        before = await inspect_downstream_setup(runtime.database, "alpha")
        assert isinstance(before, DownstreamSnapshot)
        pending = await setup.prepare(PrepareDownstreamSetup(
            "", "", uuid4(), "", "", "", connector_id="alpha", expected_revision=before.revision,
        ))
        assert isinstance(pending, PendingDownstreamSetup)
        correction = ReprepareDownstreamSetup(
            review_version=0, endpoint_url=before.definition.endpoint_url, credential_action="replace",
            authentication=StaticAuthentication(auth_type="static_bearer"),
        )
        review = await setup.reprepare(pending.setup_id, correction)
        assert isinstance(review, PendingDownstreamSetup)
        probe = AsyncMock()
        update = updater(work, probe)
        with pytest.raises(DownstreamSetupConflict):
            await update.update(before.definition, before.definition, "fresh", setup_id=pending.setup_id, review_version=0)
        probe.probe.assert_not_awaited()

        async def change_during_probe(_configuration: object) -> ProbeCapabilities:
            nonlocal now
            if race == "expire":
                now = pending.expires_at
            elif race == "cancel":
                await setup.cancel(pending.setup_id)
            else:
                await setup.reprepare(pending.setup_id, correction.model_copy(update={"review_version": 1}))
            return ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=before.definition.endpoint_url)

        probe.probe.side_effect = change_during_probe
        with pytest.raises(DownstreamSetupConflict):
            await update.update(before.definition, before.definition, "fresh", setup_id=pending.setup_id, review_version=1)
        probe.probe.assert_awaited_once()
        current = await setup.browser_review(pending.setup_id)
        if race == "reprepare":
            assert isinstance(current, PendingDownstreamUpdate)
            assert current.review_version == 2
        else:
            assert isinstance(current, ClosedDownstreamSetup)
            assert current.reason == ("cancelled" if race == "cancel" else "expired")
        assert phases == []
        assert await inspect_downstream_setup(runtime.database, "alpha") == before
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_unknown_setup_conflicts_before_database_writes() -> None:
    runtime = await prepared_inmemory_runtime()
    phases: list[str] = []
    try:
        harness = await database_harness(runtime.database, phases.append)
        initial = aggregate_command()
        await harness.unit_of_work.create(initial)
        phases.clear()
        candidate = initial.definition.model_copy(update={"display_name": "Renamed"})
        with pytest.raises(DownstreamSetupConflict):
            await updater(harness.unit_of_work, AsyncMock()).update(
                initial.definition, candidate, "", setup_id=uuid4(), review_version=0
            )
        assert phases == []
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["auth_rejected", "invalid_mcp_protocol", "timeout"])
async def test_failed_setup_discovery_allows_one_corrected_commit(reason: ProbeFailureCode) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        phases: list[str] = []
        harness = await database_harness(runtime.database, phases.append)
        await harness.unit_of_work.create(aggregate_command())
        phases.clear()
        before = await inspect_downstream_setup(runtime.database, "alpha")
        assert isinstance(before, DownstreamSnapshot)
        setup = DownstreamSetupService(runtime.database, clock=utc_now)
        request = PrepareDownstreamSetup(
            "", "", uuid4(), "", "", "", connector_id="alpha", expected_revision=before.revision,
            authentication=StaticAuthentication(auth_type="static_bearer"), credential_action="replace",
        )
        pending = await setup.prepare(request)
        assert isinstance(pending, PendingDownstreamSetup)

        def discover(configuration: StaticBearerConnectionConfiguration) -> ProbeResult:
            token = configuration.bearer_token.get_secret_value()
            if token == "failed-secret":
                return ProbeFailed(code=reason)
            assert token == "corrected-secret"
            return ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=before.definition.endpoint_url)

        probe = AsyncMock()
        probe.probe.side_effect = discover
        update = updater(harness.unit_of_work, probe)

        async def submit(token: str) -> ConnectorDefinition:
            return await update.update(
                before.definition, before.definition, token, setup_id=pending.setup_id, review_version=0,
            )

        with pytest.raises(DownstreamConnectorValidationError) as failure:
            await submit("failed-secret")
        assert failure.value.code == reason
        assert phases == []
        assert await inspect_downstream_setup(runtime.database, "alpha") == before
        assert await setup.status_by_id(pending.setup_id) == pending
        assert await submit("corrected-secret") == before.definition
        receipt = await setup.status_by_key(request.idempotency_key)
        assert isinstance(receipt, RegisteredDownstreamSetup)
        assert receipt.connector_id == "alpha"
        with pytest.raises(DownstreamSetupConflict):
            await submit("replayed-secret")
        assert phases.count("credential") == 1
        assert [call.args[0].bearer_token.get_secret_value() for call in probe.probe.await_args_list] == [
            "failed-secret", "corrected-secret",
        ]
    finally:
        await runtime.shutdown()
