from asyncio import CancelledError, Event, create_task
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr, ValidationError
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.configuration import PrefixedTestCipher, UnavailableConfigurationCipher
from tests.support.sdk_configuration import allow_commit, binding_selection, put_binding, remove_saved_binding, valid_settings
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from tests.umbod.core.filesystem.test_database_persistence import FailingCommitDatabase
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.managed.evidence import inventory_row
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, SdkConnectorDrafts,
)
from umbod.core.connectors.sdk.drafts.queries import revision_filter
from umbod.core.connectors.sdk.drafts.schema import REVISION_TABLE
from umbod.core.connectors.sdk.managed.binding_deletion import (
    BindingFailure, PreparedBindingDeletion, delete_binding_in_session, prepare_binding_in_session,
)
from umbod.core.connectors.sdk.managed.catalog_models import SavedConfiguration, StaleConfiguration
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.configuration import (
    PreparedConfiguration, apply_reviewed_configuration_in_session, prepare_configuration_in_session, validate_candidate,
)
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.target_binding_store import RemoveBinding
from umbod.core.connectors.sdk.managed.deletion_store import DatabaseManagedConnectorDeletion
from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.core.connectors.sdk.managed.http_authentication import (
    BearerSdkHttp, HeaderTokenSdkHttp, OAuth2SdkHttp, SdkHttpAuthenticationError, SdkHttpAuthenticationErrorCode,
    SdkHttpAuthenticationKey, SdkHttpAuthorizationUnavailable, UnauthenticatedSdkHttp,
    accepts_authentication, accepts_credentials, accepts_metadata, authentication_metadata,
)
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.sdk.managed.models import (
    InactiveConnectorSnapshot, ManagedConnectorReceipt, SdkConnectorSubmission,
)
from umbod.core.connectors.sdk.managed.pinned_source import EffectiveSdkPin, PinnedSdkSourceUnavailable
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.sdk.managed.schema import (
    MANAGED_ACTIVE_REVISION_TABLE, MANAGED_HTTP_AUTHENTICATION_TABLE, MANAGED_HTTP_TARGET_TABLE,
    MANAGED_INVENTORY_TABLE, ManagedInventoryKey,
    ManagedActiveRevision, ManagedHttpAuthenticationRow, ManagedTargetKey, ManagedTargetRow,
)
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, DeleteQuery, InsertCommand, NoFilter, PersistenceDecodingError, PersistenceOperationError, PydanticJsonCodec,
    Query, ReadSession, TransactionMode, Unordered, UpsertCommand,
)

_SECRET = "test-sdk-configuration-secret"
_TOKEN = "private-tracker-token"
_AUTHENTICATION = BearerSdkHttp(
    origin="https://tracker.example", authentication_type="bearer", bearer_token=SecretStr(_TOKEN),
)
_TARGET = "issues"
_OAUTH = OAuth2SdkHttp(
    origin=_AUTHENTICATION.origin, authentication_type="oauth2", token_endpoint="https://accounts.example/oauth2/token",
    client_id="private-client-id", client_secret=SecretStr(_TOKEN), scopes=["issues:write", "issues:read"],
)


@dataclass(frozen=True)
class ManagedHttpFixture:
    database: Database
    connector_id: UUID
    author: AdministratorDraftAuthor
    receipt: DraftReceipt
    snapshot: InactiveConnectorSnapshot

    @property
    def key(self) -> SdkHttpAuthenticationKey:
        return SdkHttpAuthenticationKey(self.connector_id, self.receipt.revision_id, _TARGET)


async def _prepare(database: Database, *, required_scopes: tuple[str, ...], **token_headers: str) -> ManagedHttpFixture:
    author = DraftAuthor("test-issuer", "test-admin")
    admin = AdministratorDraftAuthor(author)
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    receipt = await drafts.create(admin, "original source")
    submission = SdkConnectorSubmission(
        receipt,
        "offline-profile",
        InactiveConnectorSnapshot(
            declared_connector_id="probe",
            display_name="Probe",
            description="Probe external data",
            configuration_schema_json='{"type":"object","properties":{},"additionalProperties":false}',
            capabilities=tool_capabilities("probe", "Probe", {}),
            capability_description="Read issue data",
            targets=http_inventory(ManagedHttpTargetDeclaration(
                target_id=_TARGET, description="Read issues", token_headers=token_headers,
                authentication="oauth2" if required_scopes else "unspecified", scopes=list(required_scopes),
            ),),
        ),
        author,
    )
    managed = await DatabaseManagedConnectorStore(database).submit(submission)
    assert isinstance(managed, ManagedConnectorReceipt)
    return ManagedHttpFixture(database, managed.connector_id, admin, receipt, submission.snapshot)


async def _switch_inventory(session: DatabaseSession, fixture: ManagedHttpFixture, revision: DraftReceipt) -> None:
    pin = EffectiveSdkPin(revision, "offline-profile")
    key = ManagedInventoryKey(connector_id=str(fixture.connector_id))
    row = inventory_row(key.connector_id, fixture.snapshot, pin)
    await session.upsert(MANAGED_INVENTORY_TABLE, UpsertCommand(key=key, row=row))


class TestOAuth2Authentication:
    @pytest.mark.parametrize("endpoint", [
        "http://auth.example/token", "https://auth.example:443/token", "https://user@auth.example/token",
        "https://auth.example/token?", "https://auth.example/token#fragment", "https://127.0.0.1/token",
        "https://auth.localhost/token", "https://localhost/token", "https://[::1]/token", "https://auth.example",
        "https://auth.example/a/../token", "https://auth.example/%2f", "https://auth.example//elsewhere",
        "https://auth.example/token\n", "https://auth.example/" + "a" * 2048,
    ])
    def test_oauth_token_endpoint_rejects_unsafe_urls(self, endpoint: str) -> None:
        with pytest.raises(ValidationError):
            OAuth2SdkHttp.model_validate({**_OAUTH.model_dump(), "token_endpoint": endpoint})

    @pytest.mark.parametrize(("field", "value"), [
        ("client_id", ""), ("client_id", "client:extra"), ("client_id", "x" * 257), ("client_id", "bad\nclient"),
        ("client_secret", ""), ("client_secret", "bad\rsecret"), ("client_secret", "x" * 4097),
        ("scopes", [""]), ("scopes", ["read", "read"]), ("scopes", ["read write"]), ("scopes", ["x" * 129]),
        ("scopes", [str(i) for i in range(33)]),
    ])
    def test_oauth_invalid_credentials_do_not_echo_inputs(self, field: str, value: object) -> None:
        with pytest.raises(ValidationError) as failure:
            OAuth2SdkHttp.model_validate({**_OAUTH.model_dump(), field: value})
        assert _TOKEN not in str(failure.value)
        assert _OAUTH.client_id not in str(failure.value)

    @pytest.mark.parametrize(("requirement", "accepted"), [
        ("unspecified", {"none", "bearer", "oauth2"}), ("none", {"none"}),
        ("bearer", {"bearer", "oauth2"}), ("oauth2", {"oauth2"}),
    ])
    def test_declared_authentication_limits_credentials(self, requirement: str, accepted: set[str]) -> None:
        target = ManagedHttpTargetDeclaration.model_validate({"target_id": _TARGET, "description": "Issues", "authentication": requirement})
        assert {kind for kind in ("none", "bearer", "oauth2", "header_token") if accepts_authentication(target, kind)} == accepted

    def test_oauth_requires_a_scope_superset_and_cannot_replace_header_slots(self) -> None:
        target = ManagedHttpTargetDeclaration(target_id=_TARGET, description="Issues", authentication="oauth2", scopes=["issues:read"])
        headers = ManagedHttpTargetDeclaration(target_id=_TARGET, description="Issues", token_headers={"key": "X-Key"})
        assert accepts_credentials(target, _OAUTH)
        assert not accepts_credentials(headers, _OAUTH)
        assert not accepts_metadata(target, authentication_metadata(_OAUTH).model_copy(update={"scopes": ["issues:write"]}))

    @pytest.mark.asyncio
    async def test_oauth_credentials_are_encrypted_as_a_set_and_only_approval_metadata_is_visible(self) -> None:
        runtime = create_inmemory_runtime()
        await runtime.readiness.ensure_ready()
        fixture = await _prepare(runtime.database, required_scopes=("issues:read",))
        store = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
        await put_binding(fixture.database, store, fixture.key, _OAUTH)
        saved = await store.read(fixture.connector_id)
        entry = saved.configured[_TARGET]
        assert saved.ready
        assert entry.authentication.model_dump() == {
            "origin": _OAUTH.origin, "authentication_type": "oauth2", "token_endpoint": _OAUTH.token_endpoint,
            "scopes": ["issues:read", "issues:write"],
        }
        assert await store.oauth2_for(fixture.key, entry.version) == _OAUTH
        revisions = {str(fixture.connector_id): str(saved.active_revision_id)}
        async with runtime.database.read_session() as session:
            assert await store.ready_connectors(session, revisions) == revisions.keys()
            row, = await session.find_many(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        for value in (_OAUTH.client_id, _TOKEN, _OAUTH.token_endpoint, *_OAUTH.scopes):
            assert value not in row.model_dump_json()
        for value in (_OAUTH.client_id, _TOKEN):
            assert value not in repr(saved) + repr(_OAUTH)

    @pytest.mark.asyncio
    async def test_oauth_rotation_invalidates_versions_and_wrong_cipher_cannot_recover_credentials(self) -> None:
        runtime = create_inmemory_runtime()
        await runtime.readiness.ensure_ready()
        fixture = await _prepare(runtime.database, required_scopes=())
        store = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
        await put_binding(fixture.database, store, fixture.key, _OAUTH)
        first = (await store.read(fixture.connector_id)).configured[_TARGET]
        rotated = _OAUTH.model_copy(update={"client_secret": SecretStr("rotated")})
        await put_binding(fixture.database, store, fixture.key, rotated)
        version = (await store.read(fixture.connector_id)).configured[_TARGET].version
        assert await store.oauth2_for(fixture.key, version) == rotated
        with pytest.raises(SdkHttpAuthorizationUnavailable):
            await store.oauth2_for(fixture.key, first.version)
        with pytest.raises(SdkHttpAuthorizationUnavailable):
            await store.bearer_token_for(fixture.key, version)
        unavailable = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher("other"), bearer_encryption_available=True)
        assert not (await unavailable.read(fixture.connector_id)).ready
        with pytest.raises(SdkHttpAuthorizationUnavailable) as failure:
            await unavailable.oauth2_for(fixture.key, version)
        assert failure.value.__context__ is failure.value.__cause__ is None

    @pytest.mark.asyncio
    async def test_oauth_retention_rebinds_to_new_revision_and_rejects_the_stale_pin(self) -> None:
        runtime = create_inmemory_runtime()
        await runtime.readiness.ensure_ready()
        fixture = await _prepare(runtime.database, required_scopes=("issues:read",))
        store = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
        await put_binding(fixture.database, store, fixture.key, _OAUTH)
        previous = await store.read(fixture.connector_id)
        next_revision = await SdkConnectorDrafts(DatabaseDraftStore(runtime.database)).save_revision(
            fixture.author, fixture.receipt.draft_id, fixture.receipt.revision_id, "new source",
        )
        assert isinstance(next_revision, DraftReceipt)
        key = ManagedTargetKey(connector_id=str(fixture.connector_id), revision_id=str(next_revision.revision_id), target_id=_TARGET)
        async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row, = await session.find_many(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))
            await session.insert(MANAGED_ACTIVE_REVISION_TABLE, InsertCommand(row=ManagedActiveRevision(
                connector_id=key.connector_id, revision_id=key.revision_id,
                source_sha256=next_revision.source_sha256, profile_id="offline-profile",
            )))
            await session.insert(MANAGED_HTTP_TARGET_TABLE, InsertCommand(row=ManagedTargetRow(
                **key.model_dump(), description="Read issues",
            )))
            await _switch_inventory(session, fixture, next_revision)
            await store.retain_in_session(session, key, row, previous.configured[_TARGET], previous.targets[0])
        retained = (await store.read(fixture.connector_id)).configured[_TARGET]
        assert retained.version != previous.configured[_TARGET].version
        new_key = SdkHttpAuthenticationKey(fixture.connector_id, next_revision.revision_id, _TARGET)
        assert await store.oauth2_for(new_key, retained.version) == _OAUTH
        with pytest.raises(SdkHttpAuthorizationUnavailable):
            await store.oauth2_for(fixture.key, previous.configured[_TARGET].version)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("change", [{"origin": "https://other.example"}, {"authentication_type": "bearer"}])
    async def test_oauth_ciphertext_cannot_be_reused_for_another_origin_or_as_a_bearer_token(self, change: dict[str, str]) -> None:
        runtime = create_inmemory_runtime()
        await runtime.readiness.ensure_ready()
        fixture = await _prepare(runtime.database, required_scopes=())
        store = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
        await put_binding(fixture.database, store, fixture.key, _OAUTH)
        async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            row, = await session.find_many(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))
            key = ManagedTargetKey(connector_id=row.connector_id, revision_id=row.revision_id, target_id=row.target_id)
            await session.upsert(MANAGED_HTTP_AUTHENTICATION_TABLE, UpsertCommand(key=key, row=row.model_copy(update=change)))
        assert not (await store.read(fixture.connector_id)).ready
        with pytest.raises(SdkHttpAuthorizationUnavailable):
            await store.oauth2_for(fixture.key, UUID(row.version))
        with pytest.raises(SdkHttpAuthorizationUnavailable):
            await store.bearer_token_for(fixture.key, UUID(row.version))

    @pytest.mark.asyncio
    async def test_oauth_insufficient_scopes_do_not_replace_an_existing_approval(self) -> None:
        runtime = create_inmemory_runtime()
        await runtime.readiness.ensure_ready()
        fixture = await _prepare(runtime.database, required_scopes=("issues:read",))
        store = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
        await put_binding(fixture.database, store, fixture.key, _OAUTH)
        saved = await store.read(fixture.connector_id)
        with pytest.raises(SdkHttpAuthenticationError) as failure:
            await put_binding(fixture.database, store, fixture.key, _OAUTH.model_copy(update={"scopes": ["issues:write"]}))
        assert failure.value.code == SdkHttpAuthenticationErrorCode.TYPE_MISMATCH
        assert (await store.read(fixture.connector_id)).configured == saved.configured


@pytest.mark.parametrize("value", ["", "a b", "a\t", "a\r\n", "a\x00", "\x7f", "é", "x" * 4097])
def test_header_token_rejects_non_visible_ascii_or_invalid_lengths(value: str) -> None:
    with pytest.raises(ValidationError):
        HeaderTokenSdkHttp(origin=_AUTHENTICATION.origin, authentication_type="header_token", header_tokens={"default": SecretStr(value)})


@pytest.mark.parametrize("slots", [(), ("Bad",), ("a-b",), ("a" * 65,), tuple(f"slot{i}" for i in range(17))])
def test_header_credentials_reject_invalid_slots_without_exposing_values(slots: tuple[str, ...]) -> None:
    with pytest.raises(ValidationError) as failure:
        HeaderTokenSdkHttp(
            origin=_AUTHENTICATION.origin, authentication_type="header_token",
            header_tokens={slot: SecretStr(_TOKEN) for slot in slots},
        )
    assert _TOKEN not in str(failure.value)


@pytest.mark.asyncio
async def test_unrecognized_header_token_is_unavailable_even_with_exact_default_slot() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=(), default="X-API-Key")
    cipher = AuthenticatedTextCipher(_SECRET)
    store = DatabaseSdkHttpAuthenticationStore(runtime.database, cipher, bearer_encryption_available=True)
    version = uuid4()
    plaintext = "\n".join((
        "portable-http-header:X-API-Key", str(fixture.connector_id), str(fixture.receipt.revision_id),
        _TARGET, _AUTHENTICATION.origin, str(version), _TOKEN,
    ))
    async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_HTTP_AUTHENTICATION_TABLE, InsertCommand(row=ManagedHttpAuthenticationRow(
            connector_id=str(fixture.connector_id), revision_id=str(fixture.receipt.revision_id), target_id=_TARGET,
            origin=_AUTHENTICATION.origin, authentication_type="header_token", encrypted_bearer_token=cipher.encrypt(plaintext),
            version=str(version),
        )))
    assert not (await store.read(fixture.connector_id)).ready
    with pytest.raises(SdkHttpAuthorizationUnavailable):
        await store.header_tokens_for(fixture.key, version, {"default": "X-API-Key"})


@pytest.mark.asyncio
async def test_header_tokens_are_bound_to_the_complete_declared_mapping_and_version() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    headers = {"key": "X-API-Key", "account": "X-Account"}
    fixture = await _prepare(runtime.database, required_scopes=(), **headers)
    store = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    tokens = {"key": SecretStr("!~:" + "a" * 4093), "account": SecretStr(_TOKEN)}
    for mismatch in ({"key": tokens["key"]}, {**tokens, "extra": tokens["key"]}):
        with pytest.raises(SdkHttpAuthenticationError) as failure:
            await put_binding(fixture.database, store, fixture.key, HeaderTokenSdkHttp(
                origin=_AUTHENTICATION.origin, authentication_type="header_token", header_tokens=mismatch,
            ))
        assert failure.value.code == SdkHttpAuthenticationErrorCode.TYPE_MISMATCH
    assert not (await store.read(fixture.connector_id)).configured
    await put_binding(fixture.database, store, fixture.key, HeaderTokenSdkHttp(
        origin=_AUTHENTICATION.origin, authentication_type="header_token", header_tokens=tokens,
    ))

    saved = await store.read(fixture.connector_id)
    version = saved.configured[_TARGET].version
    assert saved.ready
    assert await store.header_tokens_for(fixture.key, version, dict(reversed(headers.items()))) == tokens
    for mismatch in ({}, {"key": "X-API-Key"}, {"account": "X-API-Key", "key": "X-Account"}, {**headers, "key": "X-Other"}):
        with pytest.raises(SdkHttpAuthorizationUnavailable):
            await store.header_tokens_for(fixture.key, version, mismatch)
    with pytest.raises(SdkHttpAuthorizationUnavailable):
        await store.header_tokens_for(fixture.key, uuid4(), headers)
    with pytest.raises(SdkHttpAuthorizationUnavailable):
        await store.bearer_token_for(fixture.key, version)
    unavailable = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher("other"), bearer_encryption_available=True)
    assert not (await unavailable.read(fixture.connector_id)).ready
    revisions = {str(fixture.connector_id): str(saved.active_revision_id)}
    async with runtime.database.read_session() as session:
        assert await store.ready_connectors(session, revisions) == revisions.keys()
        assert not await unavailable.ready_connectors(session, revisions)
        row, = await session.find_many(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))
    assert all(token.get_secret_value() not in row.encrypted_bearer_token for token in tokens.values())


@pytest.mark.asyncio
async def test_header_token_is_unavailable_after_stored_origin_changes() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=(), default="X-API-Key")
    store = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    await put_binding(fixture.database, store, fixture.key, HeaderTokenSdkHttp(
        origin=_AUTHENTICATION.origin, authentication_type="header_token", header_tokens={"default": SecretStr(_TOKEN)},
    ))
    async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        row, = await session.find_many(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        key = ManagedTargetKey(connector_id=row.connector_id, revision_id=row.revision_id, target_id=row.target_id)
        await session.upsert(MANAGED_HTTP_AUTHENTICATION_TABLE, UpsertCommand(
            key=key, row=row.model_copy(update={"origin": "https://other.example"}),
        ))
    assert not (await store.read(fixture.connector_id)).ready
    with pytest.raises(SdkHttpAuthorizationUnavailable):
        await store.header_tokens_for(fixture.key, UUID(row.version), {"default": "X-API-Key"})


async def _candidate(
    fixture: ManagedHttpFixture, store: DatabaseSdkHttpAuthenticationStore,
    target: str, expected: dict[str, UUID],
) -> PreparedConfiguration:
    current = await DatabaseManagedConnectorCatalogStore(fixture.database).read_configuration(fixture.connector_id)
    async with fixture.database.read_session() as session:
        return await prepare_configuration_in_session(
            session, fixture.connector_id, {}, expected_revision=current.revision,
            expected_active_revision_id=fixture.receipt.revision_id, targets=create_target_readiness(fixture.database, store),
            changes=(store.reviewed_changes({target: _AUTHENTICATION}, expected),),
        )


@pytest.mark.asyncio
async def test_binding_add_then_remove_during_check_rolls_back_ready_settings(catalog_database: Database) -> None:
    fixture = await _prepare(catalog_database, required_scopes=())
    catalog = DatabaseManagedConnectorCatalogStore(catalog_database)
    store = DatabaseSdkHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    before = await catalog.read_configuration(fixture.connector_id)
    calls: list[UUID] = []

    async def concurrent(connector_id: UUID, revision_id: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        calls.append(revision_id)
        assert settings.values == {}
        await put_binding(fixture.database, store, fixture.key, _AUTHENTICATION)
        version = (await store.read(connector_id)).configured[_TARGET].version
        await remove_saved_binding(catalog_database, fixture.key, version)
        return ConnectorConfigurationCheckResult(valid=True)

    prepared = await _candidate(fixture, store, _TARGET, {})
    checked = await validate_candidate(prepared, concurrent)
    with pytest.raises(StaleConfiguration):
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)

    assert calls == [fixture.receipt.revision_id]
    current = await catalog.read_configuration(fixture.connector_id)
    assert current.configuration == before.configuration
    assert current.revision != before.revision
    assert not (await store.read(fixture.connector_id)).configured
    assert await DatabaseManagedSdkReadinessStore(catalog_database).read_status(fixture.connector_id) == "not_configured"


@pytest.mark.asyncio
async def test_failed_configuration_commit_preserves_settings_binding_version_and_events(catalog_database: Database) -> None:
    fixture = await _prepare(catalog_database, required_scopes=())
    catalog = DatabaseManagedConnectorCatalogStore(catalog_database)
    store = DatabaseSdkHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    prepared = await _candidate(fixture, store, _TARGET, {})
    checked = await validate_candidate(prepared, valid_settings)
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)
    saved = await catalog.read_configuration(fixture.connector_id)
    binding = (await store.read(fixture.connector_id)).configured[_TARGET]
    events = DatabaseEventStream(catalog_database)
    before = await events.list_after(0, 100)
    assert before[-1].event.metadata[f"http_provider.{_TARGET}"] == "bearer"
    failing = FailingCommitDatabase(catalog_database, cancelled=False)
    prepared = await _candidate(fixture, store, _TARGET, {_TARGET: binding.version})
    checked = await validate_candidate(prepared, valid_settings)
    with pytest.raises(RuntimeError, match="injected transaction failure"):
        async with failing.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await apply_reviewed_configuration_in_session(session, prepared, checked, guard=allow_commit)

    assert await catalog.read_configuration(fixture.connector_id) == saved
    assert await store.bearer_token_for(fixture.key, binding.version) == _AUTHENTICATION.bearer_token
    assert await events.list_after(0, 100) == before


@pytest.mark.asyncio
class TestBindingDeletion:
    @pytest.fixture
    def store(self, catalog_database: Database) -> DatabaseSdkHttpAuthenticationStore:
        return DatabaseSdkHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)

    async def test_reviewed_removal_requires_the_exact_checked_settings(
        self, catalog_database: Database, store: DatabaseSdkHttpAuthenticationStore,
    ) -> None:
        fixture = await _prepare(catalog_database, required_scopes=())
        await put_binding(fixture.database, store, fixture.key, _AUTHENTICATION)
        version = (await store.read(fixture.connector_id)).configured[_TARGET].version
        catalog = DatabaseManagedConnectorCatalogStore(catalog_database)
        current = await catalog.read_configuration(fixture.connector_id)
        async with catalog_database.read_session() as session:
            prepared = await prepare_configuration_in_session(
                session, fixture.connector_id, {}, expected_revision=current.revision,
                expected_active_revision_id=fixture.receipt.revision_id, targets=create_target_readiness(catalog_database, store),
                changes=(store.reviewed_changes({_TARGET: RemoveBinding.REMOVE}, {_TARGET: version}),),
            )
        replacement = await _candidate(fixture, store, _TARGET, {_TARGET: version})
        other = await validate_candidate(replacement, valid_settings)
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            with pytest.raises(StaleConfiguration):
                await apply_reviewed_configuration_in_session(session, prepared, other, guard=allow_commit)
        assert await store.bearer_token_for(fixture.key, version) == _AUTHENTICATION.bearer_token
        assert await catalog.read_configuration(fixture.connector_id) == current

    async def test_stale_delete_preserves_replacement_without_revocation(
        self, catalog_database: Database, store: DatabaseSdkHttpAuthenticationStore,
    ) -> None:
        fixture = await _prepare(catalog_database, required_scopes=())
        await put_binding(fixture.database, store, fixture.key, _AUTHENTICATION)
        previous = (await store.read(fixture.connector_id)).configured[_TARGET]
        async with catalog_database.read_session() as session:
            target = await prepare_binding_in_session(session, binding_selection(fixture.key, previous.version))
        assert isinstance(target, PreparedBindingDeletion)
        await put_binding(fixture.database, store, fixture.key, _AUTHENTICATION)
        replacement = (await store.read(fixture.connector_id)).configured[_TARGET]
        events = DatabaseEventStream(catalog_database)
        before = await events.list_after(0, 100)

        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            assert await delete_binding_in_session(session, target) is BindingFailure.CHANGED

        assert await store.bearer_token_for(fixture.key, replacement.version) == _AUTHENTICATION.bearer_token
        assert await events.list_after(0, 100) == before

    async def test_matching_delete_revokes_once_and_missing_version_is_stale(
        self, catalog_database: Database, store: DatabaseSdkHttpAuthenticationStore,
    ) -> None:
        fixture = await _prepare(catalog_database, required_scopes=())
        await put_binding(fixture.database, store, fixture.key, _AUTHENTICATION)
        current = (await store.read(fixture.connector_id)).configured[_TARGET]
        events = DatabaseEventStream(catalog_database)
        before = await events.list_after(0, 100)

        async with catalog_database.read_session() as session:
            target = await prepare_binding_in_session(session, binding_selection(fixture.key, current.version))
        assert isinstance(target, PreparedBindingDeletion)
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            codec = PydanticJsonCodec(PreparedBindingDeletion)
            target = codec.decode(codec.encode(target))
            stale = target.model_copy(update={"revision": "0" * 64})
            assert await delete_binding_in_session(session, stale) is BindingFailure.CHANGED
            assert await delete_binding_in_session(session, target) is True
            assert await delete_binding_in_session(session, target) is BindingFailure.CHANGED
        assert not (await store.read(fixture.connector_id)).configured
        revoked, = await events.list_after(before[-1].sequence, 100)
        assert revoked.event.metadata[f"http_provider.{_TARGET}"] == "removed"

    async def test_failed_commit_rolls_back_removal_and_revocation(
        self, catalog_database: Database, store: DatabaseSdkHttpAuthenticationStore,
    ) -> None:
        fixture = await _prepare(catalog_database, required_scopes=())
        await put_binding(fixture.database, store, fixture.key, _AUTHENTICATION)
        current = (await store.read(fixture.connector_id)).configured[_TARGET]
        events = DatabaseEventStream(catalog_database)
        before = await events.list_after(0, 100)
        failing = FailingCommitDatabase(catalog_database, cancelled=False)

        with pytest.raises(RuntimeError, match="injected transaction failure"):
            await remove_saved_binding(failing, fixture.key, current.version)

        assert await store.bearer_token_for(fixture.key, current.version) == _AUTHENTICATION.bearer_token
        assert await events.list_after(0, 100) == before


@pytest.mark.asyncio
async def test_target_readiness_tracks_replacement_and_removal_without_reusing_stale_credentials() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    store = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    targets = create_target_readiness(runtime.database, store)
    revisions = {str(fixture.connector_id): str(fixture.receipt.revision_id)}

    async def check(expected: bool) -> None:
        assert (await targets.support(fixture.connector_id)) == ("supported" if expected else "missing_http_authentication")
        async with runtime.database.read_session() as session:
            assert await targets.ready_connectors(session, revisions) == (frozenset(revisions) if expected else frozenset())

    await check(False)
    await put_binding(fixture.database, store, fixture.key, _AUTHENTICATION)
    await check(True)
    previous = (await store.read(fixture.connector_id)).configured[_TARGET]
    await put_binding(fixture.database, store, fixture.key, UnauthenticatedSdkHttp(origin=_AUTHENTICATION.origin, authentication_type="none"))
    await check(True)
    with pytest.raises(SdkHttpAuthorizationUnavailable):
        await store.bearer_token_for(fixture.key, previous.version)
    await remove_saved_binding(fixture.database, fixture.key, (await store.read(fixture.connector_id)).configured[_TARGET].version)
    await check(False)


@pytest.mark.asyncio
async def test_missing_required_target_blocks_discovery_without_hiding_other_connectors() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    broken = await _prepare(runtime.database, required_scopes=("issues:read",))
    async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(MANAGED_HTTP_TARGET_TABLE, DeleteQuery(NoFilter()))
    healthy = await _prepare(runtime.database, required_scopes=())
    store = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    await put_binding(healthy.database, store, healthy.key, _AUTHENTICATION)
    targets = create_target_readiness(runtime.database, store)
    with pytest.raises(ManagedCatalogUnavailable):
        await targets.support(broken.connector_id)
    revisions = {str(item.connector_id): str(item.receipt.revision_id) for item in (broken, healthy)}
    async with runtime.database.read_session() as session:
        assert await targets.ready_connectors(session, revisions) == {str(healthy.connector_id)}


@pytest.mark.asyncio
async def test_identical_authentication_replacement_and_reapproval_each_get_a_new_version() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    authentication = DatabaseSdkHttpAuthenticationStore(fixture.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    await put_binding(fixture.database, authentication, fixture.key, _AUTHENTICATION)
    first = (await authentication.read(fixture.connector_id)).configured[_TARGET]
    await put_binding(fixture.database, authentication, fixture.key, _AUTHENTICATION)
    replaced = (await authentication.read(fixture.connector_id)).configured[_TARGET]
    await remove_saved_binding(fixture.database, fixture.key, replaced.version)
    with pytest.raises(SdkHttpAuthorizationUnavailable):
        await authentication.bearer_token_for(fixture.key, replaced.version)
    assert not (await authentication.read(fixture.connector_id)).configured
    await put_binding(fixture.database, authentication, fixture.key, _AUTHENTICATION)
    reapproved = (await authentication.read(fixture.connector_id)).configured[_TARGET]

    assert len({first.version, replaced.version, reapproved.version}) == 3
    assert reapproved.authentication.origin == _AUTHENTICATION.origin
    assert reapproved.authentication.authentication_type == "bearer"
    with pytest.raises(SdkHttpAuthorizationUnavailable):
        await authentication.bearer_token_for(fixture.key, first.version)
    assert (await authentication.bearer_token_for(fixture.key, reapproved.version)).get_secret_value() == _TOKEN


@pytest.mark.asyncio
async def test_authentication_settings_do_not_follow_revision_switch_and_waiting_write_rechecks_pin() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    authentication = DatabaseSdkHttpAuthenticationStore(fixture.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    await put_binding(fixture.database, authentication, fixture.key, _AUTHENTICATION)
    next_revision = await SdkConnectorDrafts(DatabaseDraftStore(fixture.database)).save_revision(
        fixture.author, fixture.receipt.draft_id, fixture.receipt.revision_id, "new source",
    )
    assert isinstance(next_revision, DraftReceipt)
    previous = (await authentication.read(fixture.connector_id)).configured[_TARGET]
    prepared = await _candidate(fixture, authentication, _TARGET, {_TARGET: previous.version})
    checked = await validate_candidate(prepared, valid_settings)
    started = Event()

    async def write_previous_revision() -> None:
        started.set()
        async with fixture.database.session(mode=TransactionMode.SERIALIZED_WRITE) as writer:
            await apply_reviewed_configuration_in_session(writer, prepared, checked, guard=allow_commit)

    async with fixture.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        queued = create_task(write_previous_revision())
        await started.wait()
        await session.insert(MANAGED_ACTIVE_REVISION_TABLE, InsertCommand(row=ManagedActiveRevision(
            connector_id=str(fixture.connector_id), revision_id=str(next_revision.revision_id),
            source_sha256=next_revision.source_sha256, profile_id="offline-profile",
        )))
        await session.insert(MANAGED_HTTP_TARGET_TABLE, InsertCommand(row=ManagedTargetRow(
            connector_id=str(fixture.connector_id), revision_id=str(next_revision.revision_id),
            target_id=_TARGET, description="Read issues",
        )))
        await _switch_inventory(session, fixture, next_revision)
        snapshot = await authentication.read_in_session(session, fixture.connector_id)

    with pytest.raises(StaleConfiguration):
        await queued
    async with fixture.database.read_session() as session:
        assert await prepare_binding_in_session(session, binding_selection(fixture.key, uuid4())) is BindingFailure.CHANGED

    assert snapshot.active_revision_id == next_revision.revision_id
    assert [target.target_id for target in snapshot.targets] == [_TARGET]
    assert not snapshot.configured


@pytest.mark.asyncio
async def test_authentication_store_rejects_undeclared_target_mutations() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    authentication = DatabaseSdkHttpAuthenticationStore(fixture.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    undeclared = SdkHttpAuthenticationKey(fixture.connector_id, fixture.receipt.revision_id, "not_declared")

    with pytest.raises(SdkHttpAuthenticationError) as rejected_write:
        await _candidate(fixture, authentication, undeclared.target_id, {})
    async with fixture.database.read_session() as session:
        assert await prepare_binding_in_session(session, binding_selection(undeclared, uuid4())) is BindingFailure.CHANGED

    assert rejected_write.value.code == SdkHttpAuthenticationErrorCode.TARGET_UNDECLARED
    assert not (await authentication.read(fixture.connector_id)).configured


@pytest.mark.asyncio
async def test_connector_deletion_removes_stored_authentication() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    authentication = DatabaseSdkHttpAuthenticationStore(fixture.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    await put_binding(fixture.database, authentication, fixture.key, _AUTHENTICATION)
    async with fixture.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await DatabaseManagedConnectorDeletion.delete_in_session(session, fixture.connector_id)

    with pytest.raises(ManagedConnectorNotFound):
        await authentication.read(fixture.connector_id)
    async with fixture.database.read_session() as session:
        assert not await session.find_many(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(NoFilter(), AllFields(), Unordered()))


@pytest.mark.asyncio
@pytest.mark.parametrize("connector_exists", [False, True], ids=["missing-connector", "missing-revision"])
async def test_authentication_read_exit_failure_takes_precedence_over_lookup_rejection(
    catalog_database: Database, connector_exists: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    authentication = DatabaseSdkHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    connector_id = uuid4()
    error_type: type[Exception] = ManagedConnectorNotFound
    if connector_exists:
        fixture = await _prepare(catalog_database, required_scopes=())
        connector_id = fixture.connector_id
        receipt = fixture.receipt
        revision = revision_filter(str(receipt.draft_id), str(receipt.revision_id))
        async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(REVISION_TABLE, DeleteQuery(revision))
        error_type = PinnedSdkSourceUnavailable

    with pytest.raises(error_type):
        await authentication.read(connector_id)

    read_session = catalog_database.read_session

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        raise PersistenceOperationError(_TOKEN)

    monkeypatch.setattr(catalog_database, "read_session", failing_read_session)
    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await authentication.read(connector_id)

    assert not str(failure.value)
    assert failure.value.__context__ is failure.value.__cause__ is None


@pytest.mark.asyncio
async def test_authentication_read_propagates_unrelated_session_value_error(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_session = catalog_database.read_session
    error = ValueError("Unrelated session failure")

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        raise error

    monkeypatch.setattr(catalog_database, "read_session", failing_read_session)
    with pytest.raises(ValueError, match=r"^Unrelated session failure$") as failure:
        await DatabaseSdkHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True).read(uuid4())
    assert failure.value is error


@pytest.mark.asyncio
@pytest.mark.parametrize("origin,version", [(_TOKEN, "00000000-0000-4000-8000-000000000001"), (_AUTHENTICATION.origin, _TOKEN)])
async def test_authentication_read_rejects_malformed_metadata_without_exposing_values(origin: str, version: str) -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    authentication = DatabaseSdkHttpAuthenticationStore(fixture.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    async with fixture.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_HTTP_AUTHENTICATION_TABLE, InsertCommand(row=ManagedHttpAuthenticationRow(
            connector_id=str(fixture.connector_id), revision_id=str(fixture.receipt.revision_id), target_id=_TARGET,
            origin=origin, authentication_type="none", encrypted_bearer_token="", version=version,
        )))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await authentication.read(fixture.connector_id)

    assert not str(failure.value)
    assert failure.value.__context__ is failure.value.__cause__ is None


@pytest.mark.asyncio
async def test_bearer_authentication_returns_no_token_if_the_read_session_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    authentication = DatabaseSdkHttpAuthenticationStore(fixture.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    await put_binding(fixture.database, authentication, fixture.key, _AUTHENTICATION)
    version = (await authentication.read(fixture.connector_id)).configured[_TARGET].version
    read_session = fixture.database.read_session

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        raise PersistenceDecodingError(MANAGED_HTTP_AUTHENTICATION_TABLE.name, "bearer", ValueError(_TOKEN))

    monkeypatch.setattr(fixture.database, "read_session", failing_read_session)
    with pytest.raises(SdkHttpAuthorizationUnavailable) as failure:
        await authentication.bearer_token_for(fixture.key, version)

    assert not str(failure.value)
    assert failure.value.__context__ is failure.value.__cause__ is None


@pytest.mark.asyncio
@pytest.mark.parametrize("retrieve_token", [False, True], ids=["read", "bearer"])
async def test_authentication_read_operations_propagate_cancellation(
    retrieve_token: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = create_inmemory_runtime()
    fixture = SdkHttpAuthenticationKey(uuid4(), uuid4(), _TARGET)
    authentication = DatabaseSdkHttpAuthenticationStore(runtime.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True)
    started = Event()
    blocked = Event()
    read_session = runtime.database.read_session

    @asynccontextmanager
    async def blocked_read_session() -> AsyncIterator[ReadSession]:
        started.set()
        await blocked.wait()
        async with read_session() as session:
            yield session

    async def read_authentication() -> None:
        if retrieve_token:
            await authentication.bearer_token_for(fixture, uuid4())
        else:
            await authentication.read(fixture.connector_id)

    monkeypatch.setattr(runtime.database, "read_session", blocked_read_session)
    task = create_task(read_authentication())
    await started.wait()
    task.cancel()
    with pytest.raises(CancelledError):
        await task
    assert task.cancelled()


@pytest.mark.asyncio
async def test_bearer_round_trip_uses_the_injected_cipher() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    authentication = DatabaseSdkHttpAuthenticationStore(
        fixture.database, PrefixedTestCipher(), bearer_encryption_available=True,
    )
    await put_binding(fixture.database, authentication, fixture.key, _AUTHENTICATION)

    saved = await authentication.read(fixture.connector_id)
    assert await authentication.bearer_token_for(fixture.key, saved.configured[_TARGET].version) == SecretStr(_TOKEN)

    legacy = DatabaseSdkHttpAuthenticationStore(
        fixture.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True,
    )
    assert not (await legacy.read(fixture.connector_id)).ready


@pytest.mark.asyncio
@pytest.mark.parametrize(("secret", "available"), [("wrong-key", True), (_SECRET, False)])
async def test_bearer_authentication_fails_closed_when_encryption_is_unusable(secret: str, available: bool) -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    authentication = DatabaseSdkHttpAuthenticationStore(
        fixture.database, AuthenticatedTextCipher(_SECRET), bearer_encryption_available=True,
    )
    await put_binding(fixture.database, authentication, fixture.key, _AUTHENTICATION)
    saved = await authentication.read(fixture.connector_id)
    unavailable = DatabaseSdkHttpAuthenticationStore(
        fixture.database, AuthenticatedTextCipher(secret), bearer_encryption_available=available,
    )

    assert saved.ready
    unreadable = await unavailable.read(fixture.connector_id)
    assert not unreadable.ready
    assert unreadable.configured[_TARGET].authentication.authentication_type == "bearer"
    with pytest.raises(SdkHttpAuthorizationUnavailable) as failure:
        await unavailable.bearer_token_for(fixture.key, saved.configured[_TARGET].version)

    assert not str(failure.value)
    assert failure.value.__context__ is failure.value.__cause__ is None


@pytest.mark.asyncio
async def test_bearer_requires_a_configured_secret_but_none_does_not() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    fixture = await _prepare(runtime.database, required_scopes=())
    authentication = DatabaseSdkHttpAuthenticationStore(
        fixture.database, UnavailableConfigurationCipher(), bearer_encryption_available=False,
    )

    with pytest.raises(SdkHttpAuthenticationError) as failure:
        await put_binding(fixture.database, authentication, fixture.key, _AUTHENTICATION)
    assert failure.value.code == SdkHttpAuthenticationErrorCode.SECRET_UNAVAILABLE
    assert not (await authentication.read(fixture.connector_id)).ready

    await put_binding(
        fixture.database, authentication, fixture.key, UnauthenticatedSdkHttp(origin=_AUTHENTICATION.origin, authentication_type="none"),
    )
    assert (await authentication.read(fixture.connector_id)).ready
