import asyncio
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from tests.umbod.core.connectors.downstream_mcp.setup.test_personal_creation import _OWNER, _unexpected
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfigurationQuery, ReplacePersonalOAuthConfiguration, legacy_personal_oauth_settings,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import PersonalOAuthPrefill
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, DownstreamSetupConflict, DownstreamSetupResult, DownstreamSetupService, PendingPersonalReplacement,
    PreparePersonalReplacement, close_deleted_setups_in_session,
)
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewedReplacement
from umbod.core.connectors.downstream_mcp.stores import ConnectorDefinitionStoreService, SaveConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores.personal_oauth_configurations import EncryptedPersonalOAuthConfigurationStore
from umbod.core.connectors.downstream_mcp.stores.schema import CONNECTOR_DEFINITION_TABLE
from umbod.core.connectors.setup import SetupFailure, utc_now
from umbod.core.persistence import Database, TransactionMode

pytestmark = pytest.mark.asyncio

_DEFINITION = OAuthConnectorDefinition(
    connector_id="tools", display_name="Tools", endpoint_url="https://mcp.example:8443/tools", authorization_mode="personal",
)
_QUERY = PersonalOAuthConfigurationQuery(connector_id="tools")


@pytest_asyncio.fixture
async def command(database: Database) -> PreparePersonalReplacement:
    await ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE).save(SaveConnectorDefinition(definition=_DEFINITION))
    snapshot = await inspect_downstream_setup(database, "tools")
    assert isinstance(snapshot, DownstreamSnapshot)
    return PreparePersonalReplacement("tools", snapshot.revision, "legacy", uuid4(), PersonalOAuthPrefill())


@pytest.fixture
def service(database: Database) -> DownstreamSetupService:
    return DownstreamSetupService(database, clock=utc_now, cipher=AuthenticatedTextCipher("key"))


async def _prepare(service: DownstreamSetupService, command: PreparePersonalReplacement) -> DownstreamSetupResult:
    return await service.prepare_personal(command, owner=_OWNER, mechanism="browser_review", discover=_unexpected)


async def test_only_eligible_reservations_bind_the_same_legacy_installation(
    database: Database, service: DownstreamSetupService, command: PreparePersonalReplacement,
) -> None:
    store = EncryptedPersonalOAuthConfigurationStore(database, AuthenticatedTextCipher("key"))
    for invalid in (replace(command, expected_revision="a" * 64), replace(command, expected_policy_revision="stale")):
        assert await _prepare(service, invalid) == SetupFailure("ineligible")
    assert not (await store.get(_QUERY)).installation_id
    other = replace(command, idempotency_key=uuid4())
    first, second = await asyncio.gather(_prepare(service, command), _prepare(service, other))
    assert isinstance(first, PendingPersonalReplacement) and isinstance(second, PendingPersonalReplacement)
    assert first.setup_id != second.setup_id and first.policy is second.policy is None
    assert first.endpoint_url == _DEFINITION.endpoint_url
    saved = await store.get(_QUERY)
    assert UUID(saved.installation_id) and saved.policy.revision == "legacy"
    for request, pending in ((command, first), (other, second)):
        assert await service.recover_personal(request, owner=_OWNER) == pending
    changed = replace(command, personal_oauth=PersonalOAuthPrefill(requested_scopes=()))
    assert await service.recover_personal(changed, owner=_OWNER) == SetupFailure("idempotency_conflict")


async def test_unreadable_policy_does_not_close_review_but_lost_identity_does(
    database: Database, service: DownstreamSetupService, command: PreparePersonalReplacement,
) -> None:
    pending = await _prepare(service, command)
    assert isinstance(pending, PendingPersonalReplacement)
    unreadable = DownstreamSetupService(database, clock=utc_now, cipher=AuthenticatedTextCipher("other"))
    assert await unreadable.browser_review(pending.setup_id, actor=_OWNER.actor) == SetupFailure("unavailable")
    human = await service.browser_review(pending.setup_id, actor=_OWNER.actor)
    assert isinstance(human, PendingPersonalReplacement) and human.policy and human.policy.revision == "legacy"
    store = EncryptedPersonalOAuthConfigurationStore(database, AuthenticatedTextCipher("key"))
    await store.delete_connector("tools")
    assert await _prepare(service, command) == ClosedDownstreamSetup(
        pending.setup_id, pending.expires_at, "configuration_changed", pending.mechanism,
    )
    assert not (await store.get(_QUERY)).installation_id


@pytest.mark.parametrize("change", ["metadata", "installation"])
async def test_changed_target_blocks_approval_and_closes_the_review(
    database: Database, service: DownstreamSetupService, command: PreparePersonalReplacement, change: str,
) -> None:
    pending = await _prepare(service, command)
    assert isinstance(pending, PendingPersonalReplacement)
    store = EncryptedPersonalOAuthConfigurationStore(database, AuthenticatedTextCipher("key"))
    if change == "installation":
        await store.delete_connector("tools")
    else:
        definitions = ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE)
        await definitions.save(SaveConnectorDefinition(definition=_DEFINITION.model_copy(update={"display_name": "Changed"})))
    review = ReviewedReplacement(
        setup_id=pending.setup_id, actor=_OWNER.actor, expected_revision=pending.expected_revision, review_version=0,
    )
    with pytest.raises(DownstreamSetupConflict):
        await store.replace(ReplacePersonalOAuthConfiguration(
            connector_id="tools", expected_revision="legacy", settings=legacy_personal_oauth_settings(), review=review,
        ))
    assert await service.recover_personal(command, owner=_OWNER) == ClosedDownstreamSetup(
        pending.setup_id, pending.expires_at, "configuration_changed", pending.mechanism,
    )


@pytest.mark.parametrize("endpoint", ["https://mcp.example/token/private", "http://127.0.0.1:8080/tools"])
async def test_unreviewable_endpoint_cannot_be_reserved(database: Database, service: DownstreamSetupService, endpoint: str) -> None:
    unsafe = _DEFINITION.model_copy(update={"endpoint_url": endpoint})
    await ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE).save(SaveConnectorDefinition(definition=unsafe))
    snapshot = await inspect_downstream_setup(database, "tools")
    assert isinstance(snapshot, DownstreamSnapshot)
    fresh = PreparePersonalReplacement("tools", snapshot.revision, "legacy", uuid4(), PersonalOAuthPrefill())
    assert await _prepare(service, fresh) == SetupFailure("ineligible")


async def test_deletion_closes_only_the_target_and_replay_retains_the_original_decision(
    database: Database, service: DownstreamSetupService, command: PreparePersonalReplacement,
) -> None:
    pending = await _prepare(service, command)
    assert isinstance(pending, PendingPersonalReplacement)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await close_deleted_setups_in_session(session, "unrelated")
    assert await service.recover_personal(command, owner=_OWNER) == pending
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await close_deleted_setups_in_session(session, "tools")
    assert await _prepare(service, command) == ClosedDownstreamSetup(pending.setup_id, pending.expires_at, "deleted", pending.mechanism)
