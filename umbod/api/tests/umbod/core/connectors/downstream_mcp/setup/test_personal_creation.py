import json
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from pydantic import ValidationError

from umbod.core.administrator.human_interaction import Fresh
from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import ManualHint, PersonalOAuthPrefill
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, DownstreamSetupConflict, DownstreamSetupService, PendingDownstreamSetup,
    PendingPersonalCreation, PrepareDownstreamSetup, RegisteredDownstreamSetup, close_deleted_setups_in_session,
    register_setup_in_session,
)
from umbod.core.connectors.downstream_mcp.setup_identity import SetupActor, SetupOwner
from umbod.core.connectors.downstream_setup_schema import SETUP_ID, SETUPS, OAuthAuthentication, ReviewRecord, ReviewRow
from umbod.core.connectors.setup import SetupFailure, utc_now
from umbod.core.connectors.setup_queries import find_setup
from umbod.core.persistence import Database, InsertCommand, TransactionMode

pytestmark = pytest.mark.asyncio

_OWNER = SetupOwner(
    actor=SetupActor(workspace_origin="https://workspace.example", issuer="issuer", subject="author"),
    client_id="client",
)
_ADMIN = _OWNER.actor.model_copy(update={"subject": "approver"})
_FOREIGN = _ADMIN.model_copy(update={"workspace_origin": "https://other.example"})


def _command() -> PrepareDownstreamSetup:
    return PrepareDownstreamSetup(
        "", "", uuid4(), "", "", "", authentication=OAuthAuthentication(auth_type="oauth", authorization_mode="personal"),
    )


async def _unexpected(_: str) -> ManualHint:
    pytest.fail("Unexpected discovery")


async def test_inflight_replay_keeps_one_reservation_and_only_the_owner_can_recover(database: Database) -> None:
    service = DownstreamSetupService(database, clock=utc_now)
    request = replace(_command(), endpoint_url="https://MCP.example", personal_oauth=PersonalOAuthPrefill(requested_scopes=()))
    assert await service.recover_personal(request, owner=_OWNER) == Fresh()
    replay: list[PendingPersonalCreation] = []

    async def discover(endpoint: str) -> ManualHint:
        assert endpoint == "https://mcp.example/"
        pending = await service.prepare_personal(
            replace(request, endpoint_url=endpoint), owner=_OWNER, mechanism="browser_review", discover=_unexpected,
        )
        assert isinstance(pending, PendingPersonalCreation)
        assert pending.mechanism == "embedded_review" and pending.personal_oauth.metadata == ManualHint(reason="unavailable")
        replay.append(pending)
        return ManualHint(reason="unsupported")

    result = await service.prepare_personal(request, owner=_OWNER, mechanism="embedded_review", discover=discover)
    assert isinstance(result, PendingPersonalCreation)
    assert result == replace(replay[0], personal_oauth=replay[0].personal_oauth.model_copy(update={
        "metadata": ManualHint(reason="unsupported"),
    }))
    assert await service.recover_personal(request, owner=_OWNER) == result
    changed = replace(request, personal_oauth=PersonalOAuthPrefill())
    assert await service.recover_personal(changed, owner=_OWNER) == SetupFailure("idempotency_conflict")
    foreign = _OWNER.model_copy(update={"client_id": "other"})
    assert await service.recover_personal(changed, owner=foreign) == SetupFailure("not_found")
    assert await service.status_by_id(result.setup_id) == SetupFailure("not_found")
    assert await service.status_by_key(request.idempotency_key, owner=foreign) == SetupFailure("not_found")


async def test_cancellation_during_discovery_cannot_be_overwritten_by_a_late_hint_or_second_actor(database: Database) -> None:
    service = DownstreamSetupService(database, clock=utc_now)
    request = replace(_command(), endpoint_url="https://mcp.example")

    async def discover(_: str) -> ManualHint:
        pending = await service.status_by_key(request.idempotency_key, owner=_OWNER)
        assert isinstance(pending, PendingPersonalCreation)
        assert await service.cancel(pending.setup_id, actor=_FOREIGN) == SetupFailure("not_found")
        await service.cancel(pending.setup_id, actor=_ADMIN)
        return ManualHint(reason="unsupported")

    result = await service.prepare_personal(request, owner=_OWNER, mechanism="browser_review", discover=discover)
    assert isinstance(result, ClosedDownstreamSetup) and result.reason == "cancelled"
    assert await service.cancel(result.setup_id, actor=_OWNER.actor) == result
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        row = await find_setup(session, SETUPS, SETUP_ID, result.setup_id)
    assert row and row.record.decided_by == _ADMIN and row.record.personal_review.owner == _OWNER


async def test_bound_registration_requires_a_workspace_decision_and_survives_deletion_until_purge(database: Database) -> None:
    now = utc_now()
    service = DownstreamSetupService(database, clock=lambda: now)
    request = _command()
    assert await service.prepare(request) == SetupFailure("ineligible")
    pending = await service.prepare_personal(request, owner=_OWNER, mechanism="browser_review", discover=_unexpected)
    assert isinstance(pending, PendingPersonalCreation)
    assert pending.personal_oauth.metadata == ManualHint(reason="missing_endpoint")
    assert await service.browser_review(pending.setup_id, actor=_FOREIGN) == SetupFailure("not_found")
    assert await service.browser_review(pending.setup_id, actor=_ADMIN) == pending
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        with pytest.raises(DownstreamSetupConflict):
            await register_setup_in_session(session, pending.setup_id, "tools", "shared", actor=_ADMIN)
        for actor in (None, _FOREIGN):
            with pytest.raises(DownstreamSetupConflict):
                await register_setup_in_session(
                    session, pending.setup_id, "tools", "personal", actor=actor, installation_id="install", saved_policy_revision="rev",
                )
        await register_setup_in_session(
            session, pending.setup_id, "tools", "personal", actor=_ADMIN, installation_id="install", saved_policy_revision="rev",
        )
        await close_deleted_setups_in_session(session, "tools")
        row = await find_setup(session, SETUPS, SETUP_ID, pending.setup_id)
    assert row and row.record.decided_by == _ADMIN
    receipt = RegisteredDownstreamSetup(pending.setup_id, pending.expires_at, "tools", "personal", "install", "rev", "browser_review")
    assert await service.cancel(pending.setup_id, actor=_OWNER.actor) == receipt
    assert await service.recover_personal(request, owner=_OWNER) == receipt
    now += timedelta(days=1, seconds=1)
    assert await service.status_by_id(pending.setup_id, owner=_OWNER) == SetupFailure("not_found")


async def test_legacy_explicit_digest_replays_without_upgrading_or_accepting_partial_bindings(database: Database) -> None:
    service = DownstreamSetupService(database, clock=utc_now)
    request = _command()
    old = (
        b'{"kind":"pending","endpoint_url":"","display_name":"","authentication":'
        b'{"auth_type":"oauth","authorization_mode":"personal"}}'
    )
    setup_id = uuid4()
    expires = int(utc_now().timestamp()) + 900
    record = ReviewRecord.model_validate({
        "fingerprint": sha256(old).hexdigest(), "expires_at": expires, "state": json.loads(old),
    })
    row = ReviewRow(setup_id=str(setup_id), idempotency_key=str(request.idempotency_key), purge_at=expires + 86400, record=record)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(SETUPS, InsertCommand(row=row))
    replay = await service.recover_personal(request, owner=_OWNER)
    assert type(replay) is PendingDownstreamSetup and replay.setup_id == setup_id
    assert await service.browser_review(setup_id) == replay
    with pytest.raises(DownstreamSetupConflict):
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_setup_in_session(
                session, setup_id, "tools", "personal", actor=_ADMIN, installation_id="install", saved_policy_revision="rev",
            )
    with pytest.raises(ValidationError):
        ReviewRecord.model_validate({**record.model_dump(), "personal_review": {"owner": _OWNER, "mechanism": "browser_review"}})
