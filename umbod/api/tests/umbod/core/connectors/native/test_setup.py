from asyncio import create_task, gather, to_thread, wait_for
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from threading import Event
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ConfigDict, Field, SecretStr

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.administrator.connectors.native_configuration import ConfigurationConflict, NativeConfiguration
from umbod.core.configuration.admin import NativeSettings
from umbod.core.configuration.persistence.cipher import AuthenticatedTextCipher
from umbod.core.configuration.persistence.factories import create_encrypted_connector_configuration_store
from umbod.core.configuration.persistence.registry import ConnectorConfigurationRegistry
from umbod.core.configuration.persistence.service import ConnectorConfigurationService
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupService, PendingDownstreamSetup, PrepareDownstreamSetup
from umbod.core.connectors.native.registry import (
    ConnectorConfigurationCheck, ConnectorDefinitionFilter, ConnectorRegistry, InMemoryConnectorRegistry,
)
from umbod.core.connectors.native.setup import (
    NativeFreshCredentialsRequired, NativeInspection, NativePending, NativeReady, NativeReview, NativeSetupService,
)
from umbod.core.connectors.portable.setup import NeedsAttention
from umbod.core.connectors.proposals import resolve_proposal_kind
from umbod.core.connectors.setup import RETENTION_SECONDS, SetupFailure, utc_now
from umbod.core.persistence import (
    Database, DatabaseSession, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, TransactionMode,
)
from umbod.proxies import Model

pytestmark = pytest.mark.asyncio
CIPHER = AuthenticatedTextCipher("native-setup-tests")


class Settings(Model):
    host: str = Field(min_length=2)
    token: SecretStr
    port: int = Field(gt=0)
    enabled: bool


class OtherSettings(Model):
    host: str


def registry(schema: type[Model], **checks: ConnectorConfigurationCheck) -> ConnectorRegistry:
    return InMemoryConnectorRegistry([{
        "id": "test", "display_name": "Test", "description": "Test connector",
        "capability_description": "Read test results", "extension": {"source": "built-in"},
        "configuration_schema": schema, **checks,
    }], ["test"])


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.fixture
def service(database: Database) -> NativeSetupService:
    return NativeSetupService(database, registry(Settings), credential_encryption_available=True, clock=utc_now)


@pytest_asyncio.fixture
async def configuration(database: Database) -> ConnectorConfigurationService:
    return ConnectorConfigurationService(
        ConnectorConfigurationRegistry({"test": Settings}),
        await create_encrypted_connector_configuration_store(database), CIPHER,
    )


async def prepare(service: NativeSetupService, settings: dict[str, str]) -> NativePending:
    inspected = await service.inspect("test")
    assert isinstance(inspected, NativeInspection)
    pending = await service.prepare("test", inspected.revision, settings, uuid4())
    assert isinstance(pending, NativePending)
    return pending


async def test_partial_review_corrects_and_saves_without_returning_secrets(
    service: NativeSetupService, configuration: ConnectorConfigurationService,
) -> None:
    inspected = await service.inspect("test")
    assert isinstance(inspected, NativeInspection) and not inspected.configuration_saved
    assert [(item.type, item.secret) for item in inspected.fields] == [
        ("string", False), ("string", True), ("integer", False), ("boolean", False),
    ]
    key = uuid4()
    suggestion = {"host": "suggested.test", "enabled": "yes"}
    pending = await service.prepare("test", inspected.revision, suggestion, key)
    assert isinstance(pending, NativePending)
    assert await service.prepare("test", inspected.revision, suggestion, key) == pending
    assert await service.prepare("test", inspected.revision, {}, key) == SetupFailure("idempotency_conflict")
    assert await service.status_by_key(key) == pending
    review = await service.browser_review(pending.setup_id, CIPHER)
    assert isinstance(review, NativeReview) and review.settings == {**suggestion, "enabled": "true"}
    assert await service.approve(pending.setup_id, suggestion, CIPHER) == SetupFailure("configuration_failed")
    assert await configuration.get_current_configuration("test") is None
    submission = {"host": "reviewed.test", "port": "8080", "token": "private", "enabled": "true"}
    ready = await service.approve(pending.setup_id, submission, CIPHER)
    assert isinstance(ready, NativeReady) and await service.status_by_key(key) == ready
    assert await service.approve(pending.setup_id, {}, CIPHER) == ready
    assert await configuration.get_current_configuration("test") == Settings.model_validate(submission)
    updated = await service.inspect("test")
    assert isinstance(updated, NativeInspection) and updated.configuration_saved
    assert updated.revision != inspected.revision
    assert "private" not in repr(updated) and "reviewed.test" not in repr(updated)
    assert await service.prepare("test", inspected.revision, {}, uuid4()) == SetupFailure("ineligible")


@pytest.mark.parametrize("settings", [{"token": "secret"}, {"unknown": "value"}, {"port": "-1"}, {"host": "a"}, {"host": "one\ntwo"}])
async def test_invalid_or_secret_suggestions_never_create_receipts(
    service: NativeSetupService, settings: dict[str, str],
) -> None:
    key = uuid4()
    inspected = await service.inspect("test")
    assert isinstance(inspected, NativeInspection)
    assert await service.prepare("test", inspected.revision, settings, key) == SetupFailure("ineligible")
    assert await service.status_by_key(key) == SetupFailure("not_found")


async def test_reconfiguration_preserves_omissions_and_prevents_secret_redirection(
    service: NativeSetupService, configuration: ConnectorConfigurationService,
) -> None:
    original = Settings(host="one.test", port=80, enabled=False, token=SecretStr("old"))
    await configuration.save_current_configuration("test", original)
    pending = await prepare(service, {})
    review = await service.browser_review(pending.setup_id, CIPHER)
    assert isinstance(review, NativeReview)
    assert review.settings == {"host": "one.test", "port": "80", "enabled": "false"}
    ready = await service.approve(pending.setup_id, review.settings, CIPHER)
    assert isinstance(ready, NativeReady)
    assert await configuration.get_current_configuration("test") == original
    changed = await prepare(service, {"host": "two.test"})
    assert await service.approve(changed.setup_id, {"host": "two.test"}, CIPHER) == NativeFreshCredentialsRequired()
    assert await configuration.get_current_configuration("test") == original
    rotated = await service.approve(changed.setup_id, {"host": "two.test", "token": "new"}, CIPHER)
    assert isinstance(rotated, NativeReady)
    assert await configuration.get_current_configuration("test") == Settings(
        host="two.test", port=80, enabled=False, token=SecretStr("new"),
    )
    assert await service.status_by_id(pending.setup_id) == NeedsAttention(
        pending.setup_id, pending.expires_at, "configuration_changed",
    )


@pytest.mark.parametrize("failure", ["configuration_failed", "unavailable"])
async def test_failed_approval_keeps_receipt_and_credentials_for_corrected_retry(
    database: Database, configuration: ConnectorConfigurationService, failure: str,
) -> None:
    calls: list[Model] = []

    def check(candidate: Model) -> bool:
        calls.append(candidate.model_copy())
        if len(calls) == 1:
            if failure == "unavailable":
                raise TimeoutError("sensitive exception")
            return False
        candidate.host = "mutated.test"
        return True

    service = NativeSetupService(
        database, registry(Settings, configuration_check=check), credential_encryption_available=True, clock=utc_now,
    )
    original = Settings(host="one.test", port=80, enabled=False, token=SecretStr("old"))
    await configuration.save_current_configuration("test", original)
    pending = await prepare(service, {})
    await service.browser_review(pending.setup_id, CIPHER)
    assert await service.approve(pending.setup_id, {"port": "443"}, CIPHER) == NativeFreshCredentialsRequired()
    assert await service.approve(pending.setup_id, {"unknown": "secret"}, CIPHER) == SetupFailure("configuration_failed")
    assert not calls
    assert await service.approve(pending.setup_id, {"token": "bad"}, CIPHER) == SetupFailure(failure)
    assert await service.status_by_id(pending.setup_id) == pending
    assert await configuration.get_current_configuration("test") == original
    ready = await service.approve(pending.setup_id, {"port": "443", "token": "corrected"}, CIPHER)
    assert isinstance(ready, NativeReady)
    assert await service.approve(pending.setup_id, {}, CIPHER) == ready
    saved = await configuration.get_current_configuration("test")
    assert saved == Settings(host="one.test", port=443, enabled=False, token=SecretStr("corrected"))
    assert calls == [original.model_copy(update={"token": SecretStr("bad")}), saved]


class BlockingCheck:
    def __init__(self) -> None:
        self.started = Event()
        self.resume = Event()

    def __call__(self, candidate: Model) -> bool:
        self.started.set()
        return self.resume.wait(5)


async def test_cancel_during_check_prevents_installation(
    database: Database, configuration: ConnectorConfigurationService,
) -> None:
    check = BlockingCheck()
    service = NativeSetupService(
        database, registry(Settings, configuration_check=check), credential_encryption_available=True, clock=utc_now,
    )
    pending = await prepare(service, {})
    values = {"host": "one.test", "port": "80", "enabled": "false", "token": "secret"}
    approval = create_task(service.approve(pending.setup_id, values, CIPHER))
    try:
        assert await to_thread(check.started.wait, 2)
        cancelled = await wait_for(service.cancel(pending.setup_id), 2)
    finally:
        check.resume.set()
    assert await approval == cancelled == NeedsAttention(pending.setup_id, pending.expires_at, "cancelled")
    assert await configuration.get_current_configuration("test") is None


async def test_save_without_expected_revision_detects_intervening_save_and_delete(
    database: Database, configuration: ConnectorConfigurationService,
) -> None:
    check = BlockingCheck()
    connectors = registry(Settings, configuration_check=check)
    definition = connectors.get_connector_definition("test", ConnectorDefinitionFilter(availability="available"))
    assert definition is not None
    form = NativeConfiguration(definition, connectors, database, NativeSettings("test", Settings, CIPHER))
    values = {"host": "one.test", "port": "80", "enabled": "false", "token": "secret"}
    saving = create_task(form.save(values, ""))
    try:
        assert await to_thread(check.started.wait, 2)
        await wait_for(configuration.save_current_configuration("test", Settings.model_validate(values)), 2)
        await configuration.delete_current_configuration("test")
    finally:
        check.resume.set()
    with pytest.raises(ConfigurationConflict):
        await saving
    assert await configuration.get_current_configuration("test") is None


async def test_external_writes_and_schema_changes_block_stale_approval(
    database: Database, service: NativeSetupService, configuration: ConnectorConfigurationService,
) -> None:
    pending = await prepare(service, {})
    original = Settings(host="one.test", port=80, enabled=False, token=SecretStr("newer"))
    await configuration.save_current_configuration("test", original)
    assert await service.approve(pending.setup_id, {"token": "older"}, CIPHER) == NeedsAttention(
        pending.setup_id, pending.expires_at, "configuration_changed",
    )
    pending = await prepare(service, {})
    changed = NativeSetupService(database, registry(OtherSettings), credential_encryption_available=True, clock=utc_now)
    assert await changed.browser_review(pending.setup_id, CIPHER) == NeedsAttention(
        pending.setup_id, pending.expires_at, "configuration_changed",
    )
    assert await configuration.get_current_configuration("test") == original


@pytest.mark.parametrize("committed", [True, False])
async def test_uncertain_approval_recovers_both_receipt_and_credentials_or_neither(
    service: NativeSetupService, configuration: ConnectorConfigurationService, database: Database,
    monkeypatch: pytest.MonkeyPatch, committed: bool,
) -> None:
    pending = await prepare(service, {})
    submission = {"host": "reviewed.test", "port": "8080", "token": "private", "enabled": "true"}
    session = database.session

    @asynccontextmanager
    async def interrupted(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with session(mode=mode) as transaction:
            yield transaction
            if not committed:
                raise PersistenceOperationError("rollback")
        raise PersistenceOperationError("response lost")

    with monkeypatch.context() as patch:
        patch.setattr(database, "session", interrupted)
        assert await service.approve(pending.setup_id, submission, CIPHER) == SetupFailure("write_unconfirmed")
    result = await service.status_by_id(pending.setup_id)
    saved = await configuration.get_current_configuration("test")
    if committed:
        assert isinstance(result, NativeReady)
        assert saved == Settings.model_validate(submission)
    else:
        assert result == pending
        assert saved is None


async def test_recovery_keys_are_unique_across_connector_types(database: Database, service: NativeSetupService) -> None:
    downstream = DownstreamSetupService(database, clock=utc_now)
    inspection = await service.inspect("test")
    assert isinstance(inspection, NativeInspection)
    native_key, server_key = uuid4(), uuid4()
    native = await service.prepare("test", inspection.revision, {}, native_key)
    assert isinstance(native, NativePending)
    assert await downstream.prepare(PrepareDownstreamSetup("", "", native_key, "", "", "")) == SetupFailure("idempotency_conflict")
    server = await downstream.prepare(PrepareDownstreamSetup("", "", server_key, "", "", ""))
    assert isinstance(server, PendingDownstreamSetup)
    assert await service.prepare("test", inspection.revision, {}, server_key) == SetupFailure("idempotency_conflict")


async def test_competing_preparations_reserve_one_setup(database: Database, service: NativeSetupService) -> None:
    inspection = await service.inspect("test")
    assert isinstance(inspection, NativeInspection)
    key = uuid4()
    downstream = DownstreamSetupService(database, clock=utc_now)
    request = PrepareDownstreamSetup("", "", key, "", "", "")
    first, retry, server = await gather(
        service.prepare("test", inspection.revision, {}, key),
        service.prepare("test", inspection.revision, {}, key),
        downstream.prepare(request),
    )
    assert first == retry
    if isinstance(first, NativePending):
        assert server == SetupFailure("idempotency_conflict")
        assert await service.status_by_id(first.setup_id) == await service.status_by_key(key) == first
        assert await downstream.status_by_key(key) == SetupFailure("not_found")
    else:
        assert first == SetupFailure("idempotency_conflict")
        assert isinstance(server, PendingDownstreamSetup)
        assert await downstream.status_by_id(server.setup_id) == await downstream.status_by_key(key) == server
        assert await service.status_by_key(key) == SetupFailure("not_found")


async def test_downstream_can_reuse_native_key_at_purge_without_deleting_native_record(database: Database) -> None:
    now = utc_now()
    native = NativeSetupService(database, registry(Settings), credential_encryption_available=True, clock=lambda: now)
    downstream = DownstreamSetupService(database, clock=lambda: now)
    inspection = await native.inspect("test")
    assert isinstance(inspection, NativeInspection)
    key = uuid4()
    pending = await native.prepare("test", inspection.revision, {}, key)
    assert isinstance(pending, NativePending)
    request = PrepareDownstreamSetup("", "", key, "", "", "")

    now = pending.expires_at + timedelta(seconds=RETENTION_SECONDS - 1)
    assert await native.status_by_key(key) == NeedsAttention(pending.setup_id, pending.expires_at, "expired")
    assert await downstream.prepare(request) == SetupFailure("idempotency_conflict")
    now += timedelta(seconds=1)
    assert isinstance(await downstream.prepare(request), PendingDownstreamSetup)
    assert await resolve_proposal_kind(database, pending.setup_id) == "native"
    assert await native.status_by_id(pending.setup_id) == SetupFailure("not_found")
    assert await resolve_proposal_kind(database, pending.setup_id) == "not_found"


@pytest.mark.parametrize("failure, write_failure", [
    (PersistenceBusyError(), SetupFailure("unavailable")),
    (PersistenceDecodingError("setups", "record", ValueError()), SetupFailure("unavailable")),
    (PersistenceOperationError(), SetupFailure("write_unconfirmed")),
])
async def test_review_storage_failures_preserve_family_specific_outcomes(
    database: Database, service: NativeSetupService, monkeypatch: pytest.MonkeyPatch,
    failure: Exception, write_failure: SetupFailure,
) -> None:
    downstream = DownstreamSetupService(database, clock=utc_now)
    session = database.session

    @asynccontextmanager
    async def interrupted(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with session(mode=mode) as transaction:
            yield transaction
            raise failure

    monkeypatch.setattr(database, "session", interrupted)
    setup_id = uuid4()
    assert await service.status_by_id(setup_id) == SetupFailure("unavailable")
    assert await service.browser_review(setup_id, CIPHER) == write_failure
    assert await downstream.browser_review(setup_id) == SetupFailure("unavailable")
    assert await downstream.cancel(setup_id) == write_failure


async def test_intervening_save_then_delete_invalidates_empty_configuration(
    service: NativeSetupService, configuration: ConnectorConfigurationService,
) -> None:
    pending = await prepare(service, {})
    await configuration.save_current_configuration("test", Settings(
        host="one.test", port=80, enabled=False, token=SecretStr("newer"),
    ))
    await configuration.delete_current_configuration("test")
    assert await service.approve(pending.setup_id, {}, CIPHER) == NeedsAttention(
        pending.setup_id, pending.expires_at, "configuration_changed",
    )


async def test_credentials_cannot_be_saved_using_a_fallback_key(
    database: Database, service: NativeSetupService, configuration: ConnectorConfigurationService,
) -> None:
    pending = await prepare(service, {})
    insecure = NativeSetupService(database, registry(Settings), credential_encryption_available=False, clock=utc_now)
    assert await insecure.inspect("test") == SetupFailure("unavailable")
    submission = {"host": "one.test", "port": "8080", "token": "private", "enabled": "true"}
    assert await insecure.approve(pending.setup_id, submission, CIPHER) == SetupFailure("unavailable")
    assert await configuration.get_current_configuration("test") is None
    assert await service.status_by_id(pending.setup_id) == pending


async def test_strict_scalars_are_parsed_before_schema_validation(database: Database) -> None:
    class StrictSettings(Model):
        model_config = ConfigDict(strict=True)
        port: int = Field(strict=True)
        enabled: bool
        threshold: float

    strict = NativeSetupService(database, registry(StrictSettings), credential_encryption_available=False, clock=utc_now)
    pending = await prepare(strict, {"port": "443", "enabled": "yes", "threshold": "0.5"})
    review = await strict.browser_review(pending.setup_id, CIPHER)
    assert isinstance(review, NativeReview)
    assert review.settings == {"port": "443", "enabled": "true", "threshold": "0.5"}
    assert isinstance(await strict.approve(pending.setup_id, review.settings, CIPHER), NativeReady)


async def test_multiline_settings_are_not_presented_in_single_line_fields(
    service: NativeSetupService, configuration: ConnectorConfigurationService,
) -> None:
    original = Settings(host="one\ntwo", port=80, enabled=False, token=SecretStr("saved"))
    await configuration.save_current_configuration("test", original)
    pending = await prepare(service, {})
    assert await service.browser_review(pending.setup_id, CIPHER) == SetupFailure("ineligible")
    assert await service.approve(pending.setup_id, {}, CIPHER) == SetupFailure("ineligible")


async def test_cancel_expiry_and_retention(database: Database, service: NativeSetupService) -> None:
    assert await service.inspect("missing") == SetupFailure("not_found")
    cancelled = await prepare(service, {})
    assert await service.cancel(cancelled.setup_id) == NeedsAttention(cancelled.setup_id, cancelled.expires_at, "cancelled")
    assert await service.approve(cancelled.setup_id, {}, CIPHER) == await service.status_by_id(cancelled.setup_id)
    pending = await prepare(service, {})
    expired = NativeSetupService(database, registry(Settings), credential_encryption_available=True, clock=lambda: pending.expires_at)
    assert await expired.approve(pending.setup_id, {}, CIPHER) == NeedsAttention(pending.setup_id, pending.expires_at, "expired")
    later = NativeSetupService(database, registry(Settings), credential_encryption_available=True, clock=lambda: pending.expires_at + timedelta(days=1))
    assert await later.status_by_id(pending.setup_id) == SetupFailure("not_found")
