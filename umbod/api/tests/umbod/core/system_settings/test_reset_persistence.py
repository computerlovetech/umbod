import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from pydantic import ValidationError

from tests.support.system_settings import read_raw_settings, save_raw_settings
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    PersistenceBusyError,
    PersistenceOperationError,
    TransactionMode,
)
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.core.system_settings.models import SystemSettings
from umbod.core.system_settings.store import DatabaseSystemSettingsStore

pytestmark = pytest.mark.asyncio

_APPROVAL = "require_mcp_file_deletion_approval"
_PORTABLE = "portable_connectors_enabled"
_SAVED = {_APPROVAL: False, _PORTABLE: False}
_STORAGE_UNAVAILABLE = "^System settings storage is unavailable$"


@pytest.mark.parametrize("enabled", [False, True])
async def test_reset_preserves_explicit_portable_override_without_saving_approval_default(
    database: Database, enabled: bool
) -> None:
    await save_raw_settings(database, {_APPROVAL: False, _PORTABLE: enabled})

    await DatabaseSystemSettingsStore(database).reset_mcp_file_deletion_approval()

    assert await read_raw_settings(database) == [{_PORTABLE: enabled}]


async def test_reset_sanitizes_validation_failure_of_remaining_overrides(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await save_raw_settings(database, _SAVED)
    validate = SystemSettings.model_validate

    def reject_remaining(overrides: object) -> SystemSettings:
        if overrides == {_PORTABLE: False}:
            return validate({_PORTABLE: "private invalid value"})
        return validate(overrides)

    monkeypatch.setattr(SystemSettings, "model_validate", reject_remaining)

    with pytest.raises(
        SettingsStorageUnavailable, match=_STORAGE_UNAVAILABLE
    ) as failure:
        await DatabaseSystemSettingsStore(database).reset_mcp_file_deletion_approval()

    assert failure.value.__cause__ is None
    assert failure.value.__context__ is None
    assert await read_raw_settings(database) == [_SAVED]


@pytest.mark.parametrize(
    "failure_type", [PersistenceBusyError, PersistenceOperationError]
)
async def test_reset_sanitizes_failed_transaction_and_rolls_back_override_rewrite(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    failure_type: type[RuntimeError],
) -> None:
    await save_raw_settings(database, _SAVED)
    open_session = database.session

    @asynccontextmanager
    async def fail_on_exit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            yield session
            raise failure_type("private persistence details")

    monkeypatch.setattr(database, "session", fail_on_exit)

    with pytest.raises(
        SettingsStorageUnavailable, match=_STORAGE_UNAVAILABLE
    ) as failure:
        await DatabaseSystemSettingsStore(database).reset_mcp_file_deletion_approval()

    assert failure.value.__cause__ is None
    assert failure.value.__context__ is None
    assert await read_raw_settings(database) == [_SAVED]


async def test_reset_propagates_unrelated_validation_failure_and_rolls_back(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await save_raw_settings(database, _SAVED)
    open_session = database.session

    @asynccontextmanager
    async def fail_on_exit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            yield session
            SystemSettings.model_validate({_PORTABLE: "unexpected dependency defect"})

    monkeypatch.setattr(database, "session", fail_on_exit)

    with pytest.raises(ValidationError, match="unexpected dependency defect"):
        await DatabaseSystemSettingsStore(database).reset_mcp_file_deletion_approval()

    assert await read_raw_settings(database) == [_SAVED]


async def test_cancelling_reset_rolls_back_override_rewrite(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await save_raw_settings(database, _SAVED)
    open_session = database.session
    ready_to_commit = asyncio.Event()
    release_commit = asyncio.Event()

    @asynccontextmanager
    async def pause_before_commit(
        *, mode: TransactionMode
    ) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            yield session
            ready_to_commit.set()
            await release_commit.wait()

    monkeypatch.setattr(database, "session", pause_before_commit)

    async with asyncio.TaskGroup() as tasks:
        reset = tasks.create_task(
            DatabaseSystemSettingsStore(database).reset_mcp_file_deletion_approval()
        )
        await asyncio.wait_for(ready_to_commit.wait(), timeout=1)
        reset.cancel()

    assert reset.cancelled()
    assert await read_raw_settings(database) == [_SAVED]
