from asyncio import CancelledError
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Never

import pytest
import pytest_asyncio
from pydantic import SecretStr

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from tests.support.personal_oauth_diagnostics import RecordingOAuthFailureObserver
from tests.support.personal_oauth_setup import SETUP_CALLBACK, SuccessfulSetupProvider
from tests.umbod.core.connectors.downstream_mcp.test_personal_catalogue_management import FixedIdentity, ForbiddenProbe, command
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorCreator, DownstreamConnectorPreparation
from umbod.core.connectors.downstream_mcp.models import CreatePersonalOAuthConnectorDefinition, OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.oauth.administration import (
    PersonalOAuthAdministration, PersonalOAuthSetupInitializationFailed, RefreshRequired, SetupOutcome,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.authorization.models import PersonalOAuthProviderFailure
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    DynamicPublicOAuthClient,
    PersonalOAuthClient,
    PersonalOAuthConfigurationQuery,
    PersonalOAuthSettings,
    PreconfiguredConfidentialOAuthClient,
    PreconfiguredPublicOAuthClient,
    ReplacePersonalOAuthConfiguration,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.failures import OAuthFailureEvidence, OAuthFailureStage
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import (
    DiscoverPersonalOAuthSetup,
    PersonalOAuthSetupConflict,
    PersonalOAuthSetupDiscovery,
    PersonalOAuthSetupQuery,
    PersonalOAuthSetupService,
    PersonalOAuthSetupStatus,
    PersonalOAuthSetupValidation,
    StartPersonalOAuthSetup,
    ValidatePersonalOAuthSetup,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import PersonalOAuthSnapshot
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.core.connectors.downstream_mcp.stores.personal_oauth_setup import setup_clock
from umbod.core.invocation.diagnostics import NoDownstreamResponse


PUBLIC = PreconfiguredPublicOAuthClient(issuer_url="https://old.example", client_id="public")
CONFIDENTIAL = PreconfiguredConfidentialOAuthClient(
    issuer_url="https://old.example", client_id="private", client_secret=SecretStr("private-value"),
    token_endpoint_auth_method="client_secret_basic",
)


class IssuerMismatch(SuccessfulSetupProvider):
    def __init__(self, stage: OAuthFailureStage) -> None:
        self.stage = stage
        self.calls: list[str] = []

    async def validate(self, command: ValidatePersonalOAuthSetup) -> PersonalOAuthSetupValidation:
        self.calls.append("validate")
        raise PersonalOAuthProviderFailure(OAuthFailureEvidence(
            stage=self.stage, reason="issuer_mismatch", downstream_response=NoDownstreamResponse(),
        ))

    async def discover(self, command: DiscoverPersonalOAuthSetup) -> PersonalOAuthSetupDiscovery:
        self.calls.append("discover")
        return await super().discover(command)


@dataclass(frozen=True)
class Overview:
    snapshot: PersonalOAuthSnapshot
    outcome: SetupOutcome


async def present(snapshot: PersonalOAuthSnapshot, outcome: SetupOutcome) -> Overview:
    return Overview(snapshot, outcome)


def query(connector_id: str) -> PersonalOAuthSetupQuery:
    return PersonalOAuthSetupQuery(connector_id=connector_id, redirect_uri=SETUP_CALLBACK)


@pytest_asyncio.fixture
async def stores() -> AsyncIterator[DownstreamMcpStores]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield await create_downstream_mcp_stores_for_test("setup-test-secret", runtime.database)
    finally:
        await runtime.shutdown()


def creator(
    stores: DownstreamMcpStores, creator_type: type[DownstreamConnectorCreator] = DownstreamConnectorCreator,
) -> DownstreamConnectorCreator:
    identity = FixedIdentity("personal")
    return creator_type(
        stores.definitions, identity, identity, DownstreamConnectorPreparation(ForbiddenProbe()), stores.unit_of_work,
    )


def administration(
    stores: DownstreamMcpStores, provider: SuccessfulSetupProvider,
) -> PersonalOAuthAdministration[Overview]:
    failures = RecordingOAuthFailureObserver()

    @asynccontextmanager
    async def service() -> AsyncIterator[PersonalOAuthSetupService]:
        yield PersonalOAuthSetupService(stores.personal_oauth_setup, provider, failures, setup_clock)

    return PersonalOAuthAdministration(stores.personal_oauth_setup, service, failures, query, present)


@pytest.mark.asyncio
@pytest.mark.parametrize(("client", "stage", "expected"), [
    (PUBLIC, "discovery", "discovered"),
    (CONFIDENTIAL, "discovery", "discovered"),
    (DynamicPublicOAuthClient(), "discovery", "failed"),
    (PUBLIC, "registration", "failed"),
])
async def test_only_discovery_issuer_mismatches_for_preconfigured_clients_trigger_one_discovery(
    stores: DownstreamMcpStores, client: PersonalOAuthClient, stage: OAuthFailureStage, expected: str,
) -> None:
    provider = IssuerMismatch(stage)
    workflow = administration(stores, provider)
    settings = PersonalOAuthSettings(client=client, requested_scopes=("read",))
    result = await workflow.create(creator(stores), command().model_copy(update={"oauth_configuration": settings}))
    assert isinstance(result, Overview)
    assert result.outcome == "changes_required"
    assert isinstance(result.snapshot.setup, PersonalOAuthSetupStatus)
    assert result.snapshot.setup.state.status == expected
    assert result.snapshot.policy.revision == result.snapshot.setup.policy_revision
    assert "private-value" not in result.snapshot.model_dump_json()
    assert await workflow.get("personal") == result
    assert provider.calls == (["validate", "discover"] if expected == "discovered" else ["validate"])
    saved = await stores.personal_oauth_configurations.get(PersonalOAuthConfigurationQuery(connector_id="personal"))
    assert saved.policy.client == client
    assert saved.policy.requested_scopes == ("read",)
    assert not await stores.publishing.is_published("personal")


class TimeoutProvider(SuccessfulSetupProvider):
    async def validate(self, command: ValidatePersonalOAuthSetup) -> PersonalOAuthSetupValidation:
        raise TimeoutError


@pytest.mark.asyncio
async def test_timeout_after_replacement_is_retryable_without_resaving(stores: DownstreamMcpStores) -> None:
    _, original = await creator(stores).create_personal_oauth_with_revision(command())
    result = await administration(stores, TimeoutProvider()).replace(
        stores.personal_oauth_configurations,
        ReplacePersonalOAuthConfiguration(
            connector_id="personal", expected_revision=original,
            settings=PersonalOAuthSettings(client=CONFIDENTIAL, requested_scopes=("read",)),
        ),
    )
    assert isinstance(result, Overview)
    assert result.outcome == "failed"
    assert result.snapshot.policy.revision != original
    assert isinstance(result.snapshot.setup, PersonalOAuthSetupStatus)
    workflow = administration(stores, SuccessfulSetupProvider())
    checked = await workflow.check("personal", result.snapshot.setup.revision)
    assert checked.outcome == "ready"
    assert checked.snapshot.policy == result.snapshot.policy
    with pytest.raises(PersonalOAuthSetupConflict):
        await workflow.check("personal", result.snapshot.setup.revision)


@pytest.mark.asyncio
async def test_explicit_check_reports_initialization_failure_once_without_retaining_provider_exception(
    stores: DownstreamMcpStores,
) -> None:
    failures = RecordingOAuthFailureObserver()

    def unavailable() -> Never:
        raise RuntimeError("sentinel-token")

    await creator(stores).create_personal_oauth(command())
    store = stores.personal_oauth_setup
    workflow = PersonalOAuthAdministration(store, unavailable, failures, query, present)
    initial = await store.get(query("personal"))
    with pytest.raises(PersonalOAuthSetupInitializationFailed) as raised:
        await workflow.check("personal", initial.revision)
    assert raised.value.__context__ is raised.value.__cause__ is None
    assert "sentinel-token" not in str(raised.value)
    assert failures.failures == [("personal", OAuthFailureEvidence(
        stage="discovery", reason="unexpected_failure", downstream_response=NoDownstreamResponse(),
    ))]
    assert await store.get(query("personal")) == initial


@pytest.mark.asyncio
async def test_explicit_check_propagates_provider_initialization_cancellation_without_reporting(
    stores: DownstreamMcpStores,
) -> None:
    failures = RecordingOAuthFailureObserver()

    def cancelled() -> Never:
        raise CancelledError("provider cancelled")

    await creator(stores).create_personal_oauth(command())
    store = stores.personal_oauth_setup
    workflow = PersonalOAuthAdministration(store, cancelled, failures, query, present)
    initial = await store.get(query("personal"))
    with pytest.raises(CancelledError, match="provider cancelled"):
        await workflow.check("personal", initial.revision)
    assert failures.failures == []


@pytest.mark.asyncio
async def test_change_between_commit_and_check_never_checks_the_new_policy(stores: DownstreamMcpStores) -> None:
    provider = IssuerMismatch("discovery")
    failures = RecordingOAuthFailureObserver()
    revisions: list[str] = []

    @asynccontextmanager
    async def service() -> AsyncIterator[PersonalOAuthSetupService]:
        current = await stores.personal_oauth_setup.get(query("personal"))
        revisions.append(current.policy_revision)
        await stores.personal_oauth_configurations.replace(ReplacePersonalOAuthConfiguration(
            connector_id="personal", expected_revision=current.policy_revision,
            settings=PersonalOAuthSettings(client=PUBLIC, requested_scopes=("new",)),
        ))
        yield PersonalOAuthSetupService(stores.personal_oauth_setup, provider, failures, setup_clock)

    workflow = PersonalOAuthAdministration(stores.personal_oauth_setup, service, failures, query, present)
    result = await workflow.create(creator(stores), command())
    assert result == RefreshRequired(connector_id="personal", saved_revision=revisions[0])
    assert provider.calls == []
    assert (await workflow.get("personal")).outcome == "required"


@pytest.mark.asyncio
async def test_explicit_fallback_losing_its_receipt_does_not_run_discovery(stores: DownstreamMcpStores) -> None:
    provider = IssuerMismatch("discovery")
    failures = RecordingOAuthFailureObserver()
    store = stores.personal_oauth_setup

    class InterleavedService(PersonalOAuthSetupService):
        async def run(self, command: StartPersonalOAuthSetup) -> PersonalOAuthSetupStatus:
            status = await super().run(command)
            await store.start(command.model_copy(update={"expected_revision": status.revision}))
            return status

    @asynccontextmanager
    async def service() -> AsyncIterator[PersonalOAuthSetupService]:
        yield InterleavedService(store, provider, failures, setup_clock)

    settings = PersonalOAuthSettings(client=PUBLIC, requested_scopes=())
    await creator(stores).create_personal_oauth(command().model_copy(update={"oauth_configuration": settings}))
    workflow = PersonalOAuthAdministration(store, service, failures, query, present)
    initial = await store.get(query("personal"))
    with pytest.raises(PersonalOAuthSetupConflict):
        await workflow.check("personal", initial.revision)
    assert (await workflow.get("personal")).outcome == "in_progress"
    assert provider.calls == ["validate"]


@pytest.mark.asyncio
async def test_superseded_creation_returns_committed_revision_without_validating_replacement(
    stores: DownstreamMcpStores,
) -> None:
    revisions: list[str] = []

    class SupersededCreator(DownstreamConnectorCreator):
        async def create_personal_oauth_with_revision(
            self, request: CreatePersonalOAuthConnectorDefinition,
        ) -> tuple[OAuthConnectorDefinition, str]:
            definition, revision = await super().create_personal_oauth_with_revision(request)
            revisions.append(revision)
            await stores.personal_oauth_configurations.replace(ReplacePersonalOAuthConfiguration(
                connector_id=definition.connector_id, expected_revision=revision,
                settings=PersonalOAuthSettings(client=PUBLIC, requested_scopes=("replacement",)),
            ))
            return definition, revision

    provider = IssuerMismatch("discovery")
    workflow = administration(stores, provider)
    result = await workflow.create(creator(stores, SupersededCreator), command())
    assert result == RefreshRequired(connector_id="personal", saved_revision=revisions[0])
    assert provider.calls == []
    current = await workflow.get("personal")
    assert current.snapshot.policy.requested_scopes == ("replacement",)
    assert current.outcome == "required"


@pytest.mark.asyncio
async def test_failed_fallback_is_final_and_get_does_not_repeat_it(stores: DownstreamMcpStores) -> None:
    class DiscoveryTimeout(IssuerMismatch):
        async def discover(self, command: DiscoverPersonalOAuthSetup) -> PersonalOAuthSetupDiscovery:
            self.calls.append("discover")
            raise TimeoutError

    provider = DiscoveryTimeout("discovery")
    workflow = administration(stores, provider)
    settings = PersonalOAuthSettings(client=PUBLIC, requested_scopes=())
    saved = await workflow.create(creator(stores), command().model_copy(update={"oauth_configuration": settings}))
    assert saved.outcome == "failed"
    assert await workflow.get("personal") == saved
    assert provider.calls == ["validate", "discover"]
