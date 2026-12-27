from dataclasses import dataclass, replace
from uuid import UUID

import pytest
import pytest_asyncio
from pydantic import SecretStr
from umbod_sdk.connectors.api.targets import TargetRef
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.support.sdk_configuration import allow_commit, begin_saved_check, ready_snapshot, valid_settings
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.configuration.exceptions import ConnectorConfigurationSecretUnavailableError
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.configuration_submission import ConfigurationInvalid
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, SdkConnectorDrafts
from umbod.core.connectors.sdk.managed.catalog_models import SavedConfiguration, StaleConfiguration, UnsavedConfiguration
from umbod.core.connectors.sdk.managed.catalog_store import KeepSettings
from umbod.core.connectors.sdk.managed.configuration import (
    CommittedConfiguration, ConfigurationAccessDenied, PreparedConfiguration, apply_reviewed_configuration_in_session,
    prepare_configuration_in_session, validate_candidate,
)
from umbod.core.connectors.sdk.managed.configuration_evidence import ConfigurationEvidence, read_configuration_evidence
from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.core.connectors.sdk.managed.http_authentication import (
    BearerSdkHttp, SdkHttpAuthentication, UnauthenticatedSdkHttp,
)
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.target_binding_store import RemoveBinding
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.persistence import Database, PersistenceOperationError, ReadSession, TransactionMode
from umbod.core.publishing.factories import create_connector_publishing_store

pytestmark = pytest.mark.asyncio

_KEEP = KeepSettings.UNCHANGED
_TOKEN = BearerSdkHttp(origin="https://private.example", authentication_type="bearer", bearer_token=SecretStr("private-token"))
_NONE = UnauthenticatedSdkHttp(origin="https://public.example", authentication_type="none")
_SETTINGS = {"project": "private-setting"}
_FIRST = TargetRef(HTTP_INVENTORY.kind, "first")
_SECOND = TargetRef(HTTP_INVENTORY.kind, "second")


@dataclass(frozen=True)
class Workspace:
    database: Database
    connector: UUID
    http: DatabaseSdkHttpAuthenticationStore

    async def evidence(self) -> ConfigurationEvidence:
        async with self.database.read_session() as session:
            return await read_configuration_evidence(session, self.connector)

    async def prepare(
        self, settings: dict[str, str] | KeepSettings, edits: dict[str, SdkHttpAuthentication | RemoveBinding],
    ) -> PreparedConfiguration:
        evidence = await self.evidence()
        snapshot = await self.http.read(self.connector)
        versions = {name: binding.version for name, binding in snapshot.configured.items() if name in edits}
        async with self.database.read_session() as session:
            return await prepare_configuration_in_session(
                session, self.connector, settings, expected_revision=evidence.current.revision,
                expected_active_revision_id=snapshot.active_revision_id,
                changes=(self.http.reviewed_changes(edits, versions),), targets=create_target_readiness(self.database, self.http),
            )

    async def commit(self, prepared: PreparedConfiguration) -> CommittedConfiguration:
        checked = await validate_candidate(prepared, valid_settings)
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)


@pytest_asyncio.fixture
async def draft(catalog_database: Database) -> Workspace:
    author = DraftAuthor("issuer", "admin")
    draft = await SdkConnectorDrafts(DatabaseDraftStore(catalog_database)).create(AdministratorDraftAuthor(author), "source")
    targets = http_inventory(*(ManagedHttpTargetDeclaration(target_id=name, description=name) for name in ("first", "second")))
    snapshot = InactiveConnectorSnapshot(
        "probe", "Probe", "Test", '{"type":"object","properties":{"project":{"type":"string"}},"additionalProperties":false}',
        tool_capabilities("probe", "Test", {}), "Test", targets,
    )
    receipt = await DatabaseManagedConnectorStore(catalog_database).submit(SdkConnectorSubmission(draft, "profile", snapshot, author))
    assert isinstance(receipt, ManagedConnectorReceipt)
    http = DatabaseSdkHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher("key"), bearer_encryption_available=True)
    return Workspace(catalog_database, receipt.connector_id, http)


@pytest_asyncio.fixture
async def live(draft: Workspace) -> Workspace:
    await draft.commit(await draft.prepare(_SETTINGS, {"first": _TOKEN, "second": _NONE}))
    publication = await create_connector_publishing_store(draft.database)
    await publication.publish_connector(sdk_permission_id(draft.connector))
    return draft


async def test_incremental_authentication_does_not_fabricate_saved_empty_settings(draft: Workspace) -> None:
    with pytest.raises(ConfigurationInvalid):
        await draft.prepare(_KEEP, {})
    first = await draft.commit(await draft.prepare(_KEEP, {"first": _TOKEN}))
    assert (await draft.evidence()).current.configuration is UnsavedConfiguration.NOT_SAVED
    second = await draft.commit(await draft.prepare({}, {}))
    assert second.versions == first.versions
    assert second.generation != first.generation
    assert (await draft.evidence()).current.configuration == SavedConfiguration({})
    assert not (await draft.http.read(draft.connector)).ready


async def test_published_rotation_checks_retained_values_and_rotates_only_edited_versions(live: Workspace) -> None:
    before = await live.evidence()
    previous = (await live.http.read(live.connector)).configured
    prepared = await live.prepare(_KEEP, {"first": _TOKEN})
    calls: list[SavedConfiguration] = []

    async def reject(connector: UUID, revision: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        calls.append(settings)
        return ConnectorConfigurationCheckResult(valid=False)

    with pytest.raises(ConfigurationInvalid):
        await validate_candidate(prepared, reject)
    assert calls == [SavedConfiguration(_SETTINGS)]
    assert await live.evidence() == before
    assert "private" not in repr(prepared)
    committed = await live.commit(prepared)
    after = await live.evidence()
    assert after.published and after.scope == before.scope
    assert after.current.generation == committed.generation != before.current.generation
    assert str((await ready_snapshot(live.database, live.connector)).generation) == committed.generation
    assert committed.versions[_SECOND] == previous["second"].version
    assert committed.versions[_FIRST] != previous["first"].version


async def test_checked_identical_settings_are_a_no_op_but_repairing_readiness_is_not(live: Workspace) -> None:
    before = await live.evidence()
    events = DatabaseEventStream(live.database)
    previous = await events.list_after(0, 100)
    same = await live.commit(await live.prepare(_SETTINGS, {}))
    assert same.generation == before.current.generation
    assert await live.evidence() == before
    assert await events.list_after(0, 100) == previous
    pending = await begin_saved_check(live.database, live.connector)
    repaired = await live.commit(await live.prepare(_SETTINGS, {}))
    assert repaired.generation not in (same.generation, str(pending.generation))
    assert str((await ready_snapshot(live.database, live.connector)).generation) == repaired.generation


@pytest.mark.parametrize("revoke", [True, False])
async def test_unavailable_token_blocks_retention_but_can_be_revoked_or_replaced(live: Workspace, revoke: bool) -> None:
    http = DatabaseSdkHttpAuthenticationStore(live.database, AuthenticatedTextCipher("changed"), bearer_encryption_available=True)
    workspace = replace(live, http=http)
    before = await workspace.evidence()
    with pytest.raises(ConfigurationInvalid):
        await workspace.prepare(_KEEP, {"second": _NONE})
    if revoke:
        prepared = await workspace.prepare(_KEEP, {"first": RemoveBinding.REMOVE})

        async def unexpected(connector: UUID, revision: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
            pytest.fail("Emergency removal cannot depend on a working sandbox")

        checked = await validate_candidate(prepared, unexpected)
        async with live.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            removed = await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)
        assert removed.versions.keys() == {_SECOND}
        assert removed.generation != before.current.generation
        assert str((await ready_snapshot(live.database, live.connector)).generation) == removed.generation
        assert (await workspace.evidence()).published
        assert await create_target_readiness(live.database, http).support(live.connector) == "missing_http_authentication"
        with pytest.raises(ConfigurationInvalid):
            await workspace.prepare(_SETTINGS, {})
    repaired = await workspace.commit(await workspace.prepare(_KEEP, {"first": _TOKEN}))
    assert (await workspace.evidence()).published
    assert (await http.read(live.connector)).ready
    assert repaired.generation != before.current.generation


@pytest.mark.parametrize(("settings", "edits"), [
    (_SETTINGS, {"first": RemoveBinding.REMOVE}),
    (_KEEP, {"first": RemoveBinding.REMOVE, "second": _TOKEN}),
])
async def test_published_removal_cannot_include_other_edits(
    live: Workspace, settings: dict[str, str] | KeepSettings, edits: dict[str, SdkHttpAuthentication | RemoveBinding],
) -> None:
    with pytest.raises(ConfigurationInvalid):
        await live.prepare(settings, edits)


async def test_authority_is_required_after_validation_even_for_a_no_op(live: Workspace) -> None:
    before = await live.evidence()
    prepared = await live.prepare(_SETTINGS, {})
    checked = await validate_candidate(prepared, valid_settings)

    async def denied(session: ReadSession) -> bool:
        return False

    with pytest.raises(ConfigurationAccessDenied):
        async with live.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await apply_reviewed_configuration_in_session(session, prepared, checked, guard=denied)
    assert await live.evidence() == before


class RevocableCipher(AuthenticatedTextCipher):
    available: bool = True

    def decrypt(self, ciphertext: str) -> str:
        if not self.available:
            raise ConnectorConfigurationSecretUnavailableError()
        return super().decrypt(ciphertext)


async def test_retained_cipher_availability_is_rechecked_before_writing(live: Workspace) -> None:
    cipher = RevocableCipher("key")
    http = DatabaseSdkHttpAuthenticationStore(live.database, cipher, bearer_encryption_available=True)
    workspace = replace(live, http=http)
    before = await workspace.evidence()
    prepared = await workspace.prepare(_KEEP, {"second": _NONE})
    checked = await validate_candidate(prepared, valid_settings)
    cipher.available = False
    with pytest.raises(StaleConfiguration):
        async with live.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)
    assert await workspace.evidence() == before


class DamagedEncryption(AuthenticatedTextCipher):
    def encrypt(self, plaintext: str) -> str:
        return "unreadable"


async def test_failed_post_write_readiness_rolls_back_settings_both_targets_and_events(live: Workspace) -> None:
    http = DatabaseSdkHttpAuthenticationStore(live.database, DamagedEncryption("key"), bearer_encryption_available=True)
    workspace = replace(live, http=http)
    before = await live.evidence()
    events = DatabaseEventStream(live.database)
    previous = await events.list_after(0, 100)
    prepared = await workspace.prepare({"project": "changed"}, {"first": _NONE, "second": _TOKEN})
    with pytest.raises(PersistenceOperationError) as failure:
        await workspace.commit(prepared)
    assert failure.value.__context__ is failure.value.__cause__ is None
    assert await live.evidence() == before
    assert await events.list_after(0, 100) == previous


async def test_publication_aba_invalidates_candidate(live: Workspace) -> None:
    prepared = await live.prepare(_KEEP, {"first": _TOKEN})
    publication = await create_connector_publishing_store(live.database)
    identifier = sdk_permission_id(live.connector)
    await publication.unpublish_connector(identifier)
    await publication.publish_connector(identifier)
    before = await live.evidence()
    with pytest.raises(StaleConfiguration):
        await live.commit(prepared)
    assert await live.evidence() == before
