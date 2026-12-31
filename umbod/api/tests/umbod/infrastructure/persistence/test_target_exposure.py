import asyncio
from pathlib import Path

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.system_settings import read_raw_settings, save_raw_settings
from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import CreateAgent
from umbod.core.agent_tokens.factory import create_agent_credential_service
from umbod.core.credential_expiry import NeverExpires
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database, TransactionMode
from umbod.core.system_settings import (
    SetSetting,
    SettingsNamespace,
    UpdateSystemSettings,
    create_system_settings_service,
)
from umbod.core.system_settings.provider_exposure import read_provider_exposure, save_exposure_state
from umbod.core.system_settings.target_exposure import (
    NO_TARGET_EXPOSURE,
    TargetExposure,
    read_target_exposure,
    replace_target_exposure_in_session,
)
from umbod.core.tool_exposure import Exposure, ExposureState, ProviderExposure
from umbod.infrastructure.persistence.postgresql.schema_preparation import migrate_postgresql_schema

_KEY = "connector:calendar"
_POLICY = ProviderExposure(groups={"staff": Exposure(mode="deferred")})


async def _issue(database: Database, name: str) -> GrantTarget:
    service = create_agent_credential_service(database, AdministratorAccess("admin"), registry=DEFAULT_TARGET_REGISTRY)
    issued = await service.create(
        AdministratorPrincipal(memberships=("admin",)),
        CreateAgent(display_name=name, memberships=(), expires_at=NeverExpires.NEVER),
    )
    return GrantTarget(kind="agent", target_id=issued.metadata.agent_id)


async def _prepare(database: Database) -> GrantTarget:
    target = await _issue(database, "Existing")
    await save_raw_settings(database, {"provider_exposure": {
        _KEY: {"revision": 4, "policy": {"groups": {"staff": {"mode": "deferred"}}}}
    }})
    return target


async def _edit(database: Database, existing: GrantTarget) -> GrantTarget:
    new = await _issue(database, "New")
    async with database.read_session() as session:
        for target in (existing, new):
            assert await read_target_exposure(session, target, registry=DEFAULT_TARGET_REGISTRY) == NO_TARGET_EXPOSURE

    async def save_agent(target: GrantTarget, enabled: bool) -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await replace_target_exposure_in_session(
                session, target, enabled=enabled, overrides={_KEY: "code_mode"},
                registry=DEFAULT_TARGET_REGISTRY,
            )

    async def save_group() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await save_exposure_state(session, _KEY, ExposureState(revision=5, policy=_POLICY))

    service = create_system_settings_service(database)
    namespace = await service.get_namespace("administrator", SettingsNamespace.SDK_CONNECTORS)
    await asyncio.gather(save_agent(existing, True), save_agent(new, False), save_group())
    await service.patch_namespace(
        "administrator", namespace.namespace, namespace.revision, (SetSetting(key="enabled", value=False),)
    )
    result = await service.update_settings(
        "administrator", UpdateSystemSettings(require_mcp_file_deletion_approval=False)
    )
    assert result.model_dump() == {"require_mcp_file_deletion_approval": False}
    await service.reset_mcp_file_deletion_approval("administrator")
    return new


async def _verify(database: Database, existing: GrantTarget, new: GrantTarget) -> None:
    assert await read_provider_exposure(database) == {_KEY: _POLICY}
    async with database.read_session() as session:
        for target, enabled in ((existing, True), (new, False)):
            assert await read_target_exposure(session, target, registry=DEFAULT_TARGET_REGISTRY) == TargetExposure(enabled, {_KEY: "code_mode"})
    assert await read_raw_settings(database) == [{
        "sdk_connectors_enabled": False,
        "provider_exposure": {_KEY: {"revision": 5, "policy": {"groups": {"staff": {"mode": "deferred"}}}}},
        "target_exposure": {"agent": {
            existing.target_id: {_KEY: "code_mode"}, new.target_id: {_KEY: "code_mode"},
        }},
    }]


@pytest.mark.asyncio
async def test_sqlite_reopens_sparse_settings_after_concurrent_edits(tmp_path: Path) -> None:
    path = tmp_path / "exposure.sqlite"
    first = await prepared_sqlite_runtime(path)
    try:
        existing = await _prepare(first.database)
    finally:
        await first.shutdown()
    second = await prepared_sqlite_runtime(path)
    try:
        new = await _edit(second.database, existing)
    finally:
        await second.shutdown()
    third = await prepared_sqlite_runtime(path)
    try:
        await _verify(third.database, existing, new)
    finally:
        await third.shutdown()


@pytest.mark.asyncio
async def test_postgresql_reopens_sparse_settings_after_concurrent_edits() -> None:
    async with postgresql_namespace() as namespace:
        async with namespace.open_database() as first:
            await migrate_postgresql_schema(first, namespace.schema)
            existing = await _prepare(first)
        async with namespace.open_database() as second:
            new = await _edit(second, existing)
        async with namespace.open_database() as third:
            await _verify(third, existing, new)
