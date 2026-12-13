from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ConfigDict, Field, SecretStr

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.configuration.persistence.cipher import AuthenticatedTextCipher
from umbod.core.configuration.persistence.factories import create_encrypted_connector_configuration_store
from umbod.core.configuration.persistence.registry import ConnectorConfigurationRegistry
from umbod.core.configuration.persistence.service import ConnectorConfigurationService
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupService, PendingDownstreamSetup, PrepareDownstreamSetup
from umbod.core.connectors.native.registry import ConnectorRegistry, InMemoryConnectorRegistry
from umbod.core.connectors.native.setup import (
    NativeFreshCredentialsRequired, NativeInspection, NativePending, NativeReady, NativeReview, NativeSetupService,
)
from umbod.core.connectors.portable.setup import NeedsAttention
from umbod.core.connectors.setup import SetupFailure, utc_now
from umbod.core.persistence import Database, DatabaseSession, PersistenceOperationError, TransactionMode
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


def registry(schema: type[Model]) -> ConnectorRegistry:
    return InMemoryConnectorRegistry([{
        "id": "test", "display_name": "Test", "description": "Test connector",
        "capability_description": "Read test results", "extension": {"source": "built-in"},
        "configuration_schema": schema,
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
