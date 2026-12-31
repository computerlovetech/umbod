from operator import setitem

import pytest
from pydantic import ValidationError

from tests.support.system_settings import read_raw_settings
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import CreateAgent
from umbod.core.agent_tokens.factory import create_agent_credential_service
from umbod.core.credential_expiry import NeverExpires
from umbod.core.group_grants.gates import domain_enabled, set_domain_enabled
from umbod.core.group_grants.lifecycle import delete_target_grants_in_session
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import (
    DEFAULT_TARGET_REGISTRY,
    GrantSources,
    GrantTargetNotFound,
    GrantTargetRegistry,
    TargetPolicy,
    TargetRegistration,
)
from umbod.core.messaging import DatabaseEventStream
from umbod.core.persistence import Database, ReadSession, TransactionMode
from umbod.core.system_settings import SystemSettings
from umbod.core.system_settings.target_exposure import (
    NO_TARGET_EXPOSURE,
    TargetExposure,
    read_target_exposure,
    replace_target_exposure_in_session,
)
from umbod.core.tool_exposure import ExposureMode

_ID = "a" * 32
_KEY = "connector:shared"
_TARGET = GrantTarget(kind="worker", target_id=_ID)
_DOMAINS = frozenset({"connectors", "skills", "tool_exposure"})


async def _resolve(session: ReadSession, target: GrantTarget) -> GrantSources:
    return GrantSources(target, ())


_REGISTRY = GrantTargetRegistry((
    *DEFAULT_TARGET_REGISTRY.adapters,
    TargetRegistration(
        "worker", TargetPolicy("replacement", _DOMAINS, frozenset({"skills", "tool_exposure"})), _resolve, None, None,
    ),
    TargetRegistration("service", TargetPolicy("replacement", _DOMAINS, frozenset()), _resolve, None, None),
    TargetRegistration("legacy", TargetPolicy("replacement", frozenset({"connectors"}), frozenset()), _resolve, None, None),
))


@pytest.mark.parametrize("value", [
    {"group": {_ID: {_KEY: "direct"}}},
    {"Agent": {_ID: {_KEY: "direct"}}},
    {"agent": {_ID.upper(): {_KEY: "direct"}}},
    {"agent": {_ID: {"internal:filesystem": "deferred"}}},
    {"agent": {_ID: {"connector:": "direct"}}},
    {"agent": {_ID: {"connector:*": "direct"}}},
    {"agent": {_ID: {"connector:sdk:BAD": "direct"}}},
    {"agent": {_ID: {"connector: bad": "direct"}}},
    {"agent": {_ID: {_KEY: "inherit"}}},
    {"agent": {_ID: {_KEY: {"mode": "direct"}}}},
])
def test_invalid_target_settings_are_rejected(value: object) -> None:
    with pytest.raises(ValidationError) as error:
        SystemSettings.model_validate({"target_exposure": value})
    assert error.value.errors()[0]["loc"][0] == "target_exposure"


def test_empty_target_maps_stay_out_of_sparse_settings() -> None:
    settings = SystemSettings(target_exposure={"worker": {_ID: {}}, "agent": {}})
    assert settings.target_exposure == {}
    assert settings.model_dump(exclude_unset=True) == {}


def test_snapshot_holds_an_immutable_copy() -> None:
    choices: dict[str, ExposureMode] = {_KEY: "direct"}
    snapshot = TargetExposure(True, choices)
    choices.clear()
    assert snapshot.active(_KEY) == "direct"
    with pytest.raises(TypeError):
        setitem(snapshot.overrides, _KEY, "deferred")


@pytest.mark.asyncio
async def test_registered_supported_targets_only(database: Database) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        with pytest.raises(GrantTargetNotFound):
            await read_target_exposure(session, _TARGET, registry=DEFAULT_TARGET_REGISTRY)
        for kind in ("group", "legacy"):
            target = _REGISTRY.target(kind, _ID)
            assert await read_target_exposure(session, target, registry=_REGISTRY) is NO_TARGET_EXPOSURE
            with pytest.raises(GrantTargetNotFound):
                await replace_target_exposure_in_session(
                    session, target, enabled=True, overrides={}, registry=_REGISTRY
                )
        service = _REGISTRY.target("service", _ID)
        assert (await read_target_exposure(session, service, registry=_REGISTRY)).enabled
        with pytest.raises(ValueError, match="opt-in"):
            await replace_target_exposure_in_session(
                session, service, enabled=False, overrides={}, registry=_REGISTRY
            )
    assert await read_raw_settings(database) == []


@pytest.mark.asyncio
async def test_stage_enable_disable_clear_is_sparse_and_independent(database: Database) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await set_domain_enabled(session, _TARGET, "skills", True, registry=_REGISTRY)
        transitions: tuple[tuple[bool, dict[str, ExposureMode]], ...] = (
            (False, {}), (False, {_KEY: "deferred"}), (True, {_KEY: "deferred"}),
            (True, {_KEY: "deferred"}), (False, {_KEY: "deferred"}), (False, {}),
        )
        for enabled, choices in transitions:
            await replace_target_exposure_in_session(
                session, _TARGET, enabled=enabled, overrides=choices, registry=_REGISTRY
            )
            snapshot = await read_target_exposure(session, _TARGET, registry=_REGISTRY)
            assert snapshot == TargetExposure(enabled, choices)
            assert snapshot.active(_KEY) == ("deferred" if enabled else None)
            assert await domain_enabled(session, _TARGET, "skills", registry=_REGISTRY)
    assert await read_raw_settings(database) == []
    events = await DatabaseEventStream(database).list_after(0, 10)
    assert len(events) == 4
    for change in events:
        assert change.event.event_type == "mcp.provider_exposure.changed"
        assert change.event.subject == "provider-exposure"
        assert change.event.metadata == {}


@pytest.mark.asyncio
async def test_identity_cleanup_and_rollback_are_kind_scoped(database: Database) -> None:
    service = create_agent_credential_service(database, AdministratorAccess("admin"), registry=DEFAULT_TARGET_REGISTRY)
    agent = await service.create(
        AdministratorPrincipal(memberships=("admin",)),
        CreateAgent(display_name="Existing", memberships=(), expires_at=NeverExpires.NEVER),
    )
    peer = _REGISTRY.target("agent", agent.metadata.agent_id)
    worker = _REGISTRY.target("worker", peer.target_id)
    choices: dict[str, ExposureMode] = {_KEY: "code_mode", "connector:other": "deferred"}
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for target in (worker, peer):
            await replace_target_exposure_in_session(
                session, target, enabled=True, overrides=choices, registry=_REGISTRY
            )
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 10)

    async def abort_deletion() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await delete_target_grants_in_session(session, worker, registry=_REGISTRY)
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        await abort_deletion()
    assert await events.list_after(0, 10) == before
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        saved = TargetExposure(True, choices)
        assert await read_target_exposure(session, worker, registry=_REGISTRY) == saved
        await delete_target_grants_in_session(session, worker, registry=_REGISTRY)
        assert await read_target_exposure(session, worker, registry=_REGISTRY) == NO_TARGET_EXPOSURE
        assert await read_target_exposure(session, peer, registry=DEFAULT_TARGET_REGISTRY) == saved
    assert await read_raw_settings(database) == [{"target_exposure": {"agent": {peer.target_id: choices}}}]
