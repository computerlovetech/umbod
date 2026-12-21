import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.support.personal_discovery_events import events, rollback_snapshot
from tests.support.personal_runtime_cases import RuntimeCase
from tests.umbod.core.connectors.downstream_mcp.personal_oauth_setup.test_administration import (
    IssuerMismatch, Overview, administration, query,
)
from tests.umbod.core.connectors.downstream_mcp.setup.test_personal_creation import _ADMIN, _OWNER, _unexpected
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp import setup
from umbod.core.connectors.downstream_mcp.personal.connections import Unauthorized
from umbod.core.connectors.downstream_mcp.personal.oauth.administration import RefreshRequired
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfigurationConflict, PersonalOAuthConfigurationQuery, PersonalOAuthSettings, ReplacePersonalOAuthConfiguration,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import PersonalOAuthPrefill
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewedReplacement
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import PersonalOAuthSetupQuery, PersonalOAuthSnapshot
from umbod.core.connectors.setup import REVIEW_SECONDS, utc_now

pytestmark = pytest.mark.asyncio


async def _prepare(
    case: RuntimeCase, scopes: tuple[str, ...],
) -> tuple[setup.DownstreamSetupService, ReplacePersonalOAuthConfiguration]:
    service = setup.DownstreamSetupService(case.database, clock=utc_now, cipher=AuthenticatedTextCipher("runtime-secret"))
    target = await inspect_downstream_setup(case.database, "personal")
    assert isinstance(target, DownstreamSnapshot)
    policy = (await case.bundle.personal_oauth_setup.snapshot(query("personal"))).policy
    pending = await service.prepare_personal(
        setup.PreparePersonalReplacement(
            "personal", target.revision, policy.revision, uuid4(), PersonalOAuthPrefill(requested_scopes=("proposed",)),
        ),
        owner=_OWNER, mechanism="browser_review", discover=_unexpected,
    )
    assert isinstance(pending, setup.PendingPersonalReplacement)
    return service, ReplacePersonalOAuthConfiguration(
        connector_id="personal", expected_revision=policy.revision,
        settings=PersonalOAuthSettings(requested_scopes=scopes, client=policy.client),
        review=ReviewedReplacement(setup_id=pending.setup_id, actor=_ADMIN, expected_revision=target.revision, review_version=0),
    )


@pytest.mark.parametrize("scopes", [("read",), ("read", "write")], ids=["effective", "unchanged"])
async def test_only_winning_approval_registers_and_checks_the_confirmed_policy(
    discovery_runtime_case: RuntimeCase, scopes: tuple[str, ...],
) -> None:
    case = discovery_runtime_case
    stores = case.bundle
    service, command = await _prepare(case, scopes)
    provider = IssuerMismatch("registration")
    workflow = administration(stores, provider)
    connection = await stores.personal_connections.get(case.query.key)
    before = await events(case.database)
    approvals = (workflow.replace(stores.personal_oauth_configurations, command) for _ in range(2))
    results = await asyncio.gather(*approvals, return_exceptions=True)
    saved, = [result.snapshot for result in results if isinstance(result, Overview)]
    assert any(isinstance(result, (setup.DownstreamSetupConflict, PersonalOAuthConfigurationConflict)) for result in results)
    assert provider.calls == ["validate"]
    assert saved.setup.state.status == "failed"
    assert saved.policy.requested_scopes == scopes
    receipt = await service.status_by_id(command.review.setup_id, owner=_OWNER)
    assert isinstance(receipt, setup.RegisteredDownstreamSetup)
    assert receipt.installation_id and receipt.installation_id == saved.installation_id
    assert receipt.saved_policy_revision == saved.policy.revision
    emitted = (await events(case.database))[len(before):]
    updated = await stores.personal_connections.get(case.query.key)
    changed = scopes != case.grant.requested_scopes
    assert (saved.policy.revision != case.grant.configuration_revision) == changed
    assert isinstance(updated.authorization, Unauthorized) if changed else updated == connection
    assert await stores.publishing.is_published("personal") == (not changed)
    expected_events = ["connector.publication.changed", "connector.discovery.changed"] if changed else []
    assert [item.event.event_type for item in emitted] == expected_events


@pytest.mark.parametrize("failure", ["receipt_failure", "expired_before_registration", "foreign_workspace"])
async def test_failed_registration_rolls_back_policy_connection_publication_and_events(
    discovery_runtime_case: RuntimeCase, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    case = discovery_runtime_case
    service, command = await _prepare(case, ("read",))
    provider = IssuerMismatch("registration")
    workflow = administration(case.bundle, provider)
    before = await rollback_snapshot(case.database)
    previous_events = await events(case.database)
    with monkeypatch.context() as patch:
        expected: type[Exception] = setup.DownstreamSetupConflict
        if failure == "foreign_workspace":
            actor = _ADMIN.model_copy(update={"workspace_origin": "https://other.invalid"})
            command = command.model_copy(update={"review": command.review.model_copy(update={"actor": actor})})
        elif failure == "expired_before_registration":
            patch.setattr(setup.service, "utc_now", lambda: utc_now() + timedelta(seconds=REVIEW_SECONDS))
        else:
            patch.setattr(setup.service, "_save", AsyncMock(side_effect=RuntimeError("receipt failed")))
            expected = RuntimeError
        with pytest.raises(expected):
            await workflow.replace(case.bundle.personal_oauth_configurations, command)
    assert await rollback_snapshot(case.database) == before
    assert await events(case.database) == previous_events
    assert isinstance(await service.status_by_id(command.review.setup_id, owner=_OWNER), setup.PendingPersonalReplacement)
    assert not provider.calls


@pytest.mark.parametrize("lose_before_snapshot", [True, False], ids=["before_snapshot", "before_lease"])
async def test_lost_legacy_installation_does_not_check_another_policy_with_the_same_revision(
    discovery_runtime_case: RuntimeCase, monkeypatch: pytest.MonkeyPatch, lose_before_snapshot: bool,
) -> None:
    case = discovery_runtime_case
    store = case.bundle.personal_oauth_configurations
    await store.delete_connector("personal")
    service, command = await _prepare(case, ())
    snapshot = case.bundle.personal_oauth_setup.snapshot

    async def lose_installation(request: PersonalOAuthSetupQuery | PersonalOAuthConfigurationQuery) -> PersonalOAuthSnapshot:
        monkeypatch.setattr(case.bundle.personal_oauth_setup, "snapshot", snapshot)
        if lose_before_snapshot:
            await store.delete_connector(request.connector_id)
        current = await snapshot(request)
        if not lose_before_snapshot:
            await store.delete_connector(request.connector_id)
        return current

    monkeypatch.setattr(case.bundle.personal_oauth_setup, "snapshot", lose_installation)
    provider = IssuerMismatch("registration")
    result = await administration(case.bundle, provider).replace(store, command)
    assert result == RefreshRequired(connector_id="personal", saved_revision="legacy")
    assert not provider.calls
    assert (await case.bundle.personal_oauth_setup.get(query("personal"))).state.status == "required"
    receipt = await service.status_by_id(command.review.setup_id, owner=_OWNER)
    assert isinstance(receipt, setup.RegisteredDownstreamSetup)
    assert receipt.installation_id and receipt.saved_policy_revision == "legacy"
