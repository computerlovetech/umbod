from dataclasses import replace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr, ValidationError
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.support.sdk_configuration import put_binding
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.configuration_submission import ConfigurationInvalid
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, SdkConnectorDrafts
from umbod.core.connectors.sdk.managed.binding_batch import (
    BindingBatch, BindingBatchMismatch, BindingBatchService, BindingBatchUnavailable, PreparedBindingBatch,
)
from umbod.core.connectors.sdk.managed.catalog_models import SavedConfiguration, StaleConfiguration
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore, KeepSettings
from umbod.core.connectors.sdk.managed.configuration import RejectedSettings
from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.core.connectors.sdk.managed.http_authentication import (
    BearerSdkHttp, HeaderTokenSdkHttp, OAuth2SdkHttp, SdkHttpAuthentication, SdkHttpAuthenticationKey,
)
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore, remove_http_in_session
from umbod.core.connectors.sdk.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.schema import ManagedTargetKey
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.target_binding_store import RemoveBinding
from umbod.core.persistence import Database, TransactionMode

pytestmark = pytest.mark.asyncio

_ORIGIN = "https://private.example"
_BEARER = BearerSdkHttp(origin=_ORIGIN, authentication_type="bearer", bearer_token=SecretStr("private-bearer"))
_HEADER = HeaderTokenSdkHttp(
    origin=_ORIGIN, authentication_type="header_token", header_tokens={"first": SecretStr("private-one"), "last": SecretStr("private-two")},
)
_OAUTH = OAuth2SdkHttp(
    origin=_ORIGIN, authentication_type="oauth2", token_endpoint="https://private.example/token", scopes=["read", "write"],
    client_id="private-client", client_secret=SecretStr("private-secret"),
)
_KEY = "private-review-key"
_INTERACTION = uuid4()


@pytest.fixture
def store(catalog_database: Database) -> DatabaseSdkHttpAuthenticationStore:
    return DatabaseSdkHttpAuthenticationStore(catalog_database, AuthenticatedTextCipher("test"), bearer_encryption_available=True)


@pytest_asyncio.fixture
async def command(catalog_database: Database, store: DatabaseSdkHttpAuthenticationStore) -> BindingBatch:
    author = DraftAuthor("issuer", "subject")
    draft = await SdkConnectorDrafts(DatabaseDraftStore(catalog_database)).create(AdministratorDraftAuthor(author), "source")
    targets = http_inventory(
        *(ManagedHttpTargetDeclaration(target_id=name, description=name) for name in ("old", "bearer", "oauth")),
        ManagedHttpTargetDeclaration(target_id="header", description="headers", token_headers={"first": "X-First", "last": "X-Last"}),
    )
    snapshot = InactiveConnectorSnapshot(
        "probe", "Probe", "Test", '{"type":"object","properties":{"workspace":{"type":"string"},"scale":{"type":"number"}},"additionalProperties":false}',
        tool_capabilities("probe", "Test", {}), "Test", targets,
    )
    receipt = await DatabaseManagedConnectorStore(catalog_database).submit(SdkConnectorSubmission(draft, "profile", snapshot, author))
    assert isinstance(receipt, ManagedConnectorReceipt)
    connector = receipt.connector_id
    await put_binding(catalog_database, store, SdkHttpAuthenticationKey(connector, draft.revision_id, "old"), _BEARER)
    version = (await store.read(connector)).configured["old"].version
    current = await DatabaseManagedConnectorCatalogStore(catalog_database).read_configuration(connector)
    return BindingBatch(
        connector, draft.revision_id, current.revision, {"workspace": "private-setting", "scale": 1},
        {"old": RemoveBinding.REMOVE, "bearer": _BEARER, "header": _HEADER, "oauth": _OAUTH}, {"old": version},
        frozenset({"expected_active_revision_id", "expected_revision", "configuration", "http_targets", "expected_http_versions"}),
    )


@pytest.fixture
def service(catalog_database: Database, store: DatabaseSdkHttpAuthenticationStore) -> BindingBatchService:
    return BindingBatchService(store, _KEY, create_target_readiness(catalog_database, store))


@pytest_asyncio.fixture
async def target(catalog_database: Database, service: BindingBatchService, command: BindingBatch) -> PreparedBindingBatch:
    async with catalog_database.read_session() as session:
        return await service.prepare_in_session(
            session, command, interaction_id=_INTERACTION, issuer="issuer", subject="subject",
        )


async def test_other_worker_matches_reordered_command_without_persisting_inputs(
    catalog_database: Database, store: DatabaseSdkHttpAuthenticationStore, command: BindingBatch, target: PreparedBindingBatch,
) -> None:
    worker = BindingBatchService(store, _KEY, create_target_readiness(catalog_database, store))
    encoded = target.model_dump_json()
    assert "private" not in encoded + repr(worker) + repr(command)
    assert command.expected_revision not in encoded
    restored = PreparedBindingBatch.model_validate_json(encoded)
    reordered = replace(command, http_targets=dict(reversed(command.http_targets.items())))
    worker.require_match(restored, reordered, interaction_id=_INTERACTION, issuer="issuer", subject="subject")
    with pytest.raises(ValidationError):
        PreparedBindingBatch.model_validate({**target.model_dump(), "updated": ("bearer",)})


@pytest.mark.parametrize("edit", [
    ("bearer", _BEARER.model_copy(update={"bearer_token": SecretStr("changed")})),
    ("header", _HEADER.model_copy(update={"header_tokens": {**_HEADER.header_tokens, "last": SecretStr("changed")}})),
    ("oauth", _OAUTH.model_copy(update={"client_secret": SecretStr("changed")})),
    ("oauth", _OAUTH.model_copy(update={"client_id": "changed"})),
    ("oauth", _OAUTH.model_copy(update={"scopes": ["write", "read"]})),
])
async def test_one_changed_credential_field_invalidates_review(
    service: BindingBatchService, command: BindingBatch, target: PreparedBindingBatch,
    edit: tuple[str, SdkHttpAuthentication],
) -> None:
    name, replacement = edit
    changed = replace(command, http_targets={**command.http_targets, name: replacement})
    with pytest.raises(BindingBatchMismatch):
        service.require_match(target, changed, interaction_id=_INTERACTION, issuer="issuer", subject="subject")


async def test_review_binds_actor_interaction_and_shared_key(
    catalog_database: Database, store: DatabaseSdkHttpAuthenticationStore, command: BindingBatch, target: PreparedBindingBatch,
) -> None:
    targets = create_target_readiness(catalog_database, store)
    for key, interaction, issuer, subject in (
        ("rotated", _INTERACTION, "issuer", "subject"), (_KEY, uuid4(), "issuer", "subject"),
        (_KEY, _INTERACTION, "other", "subject"), (_KEY, _INTERACTION, "issuer", "other"),
    ):
        with pytest.raises(BindingBatchMismatch):
            BindingBatchService(store, key, targets).require_match(target, command, interaction_id=interaction, issuer=issuer, subject=subject)
    with pytest.raises(BindingBatchUnavailable):
        BindingBatchService(store, " ", targets).require_match(target, command, interaction_id=_INTERACTION, issuer="issuer", subject="subject")


async def test_frozen_intent_includes_settings_connector_evidence_versions_and_target_set(
    service: BindingBatchService, command: BindingBatch, target: PreparedBindingBatch,
) -> None:
    for changed in (
        replace(command, configuration={"workspace": "private-setting", "scale": 1.0}),
        replace(command, configuration={"workspace": "other", "scale": 1}),
        replace(command, connector_id=uuid4()),
        replace(command, expected_active_revision_id=uuid4()),
        replace(command, expected_revision="0" * 64),
        replace(command, expected_http_versions={"old": uuid4()}),
        replace(command, http_targets={"old": RemoveBinding.REMOVE}),
    ):
        with pytest.raises(BindingBatchMismatch):
            service.require_match(target, changed, interaction_id=_INTERACTION, issuer="issuer", subject="subject")


async def test_absent_sibling_created_then_removed_invalidates_original_review(
    catalog_database: Database, store: DatabaseSdkHttpAuthenticationStore, service: BindingBatchService,
    command: BindingBatch, target: PreparedBindingBatch,
) -> None:
    connector, revision = command.connector_id, command.expected_active_revision_id
    await put_binding(catalog_database, store, SdkHttpAuthenticationKey(connector, revision, "bearer"), _BEARER)
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await remove_http_in_session(session, ManagedTargetKey.for_revision(connector, revision, "bearer"))
    async with catalog_database.read_session() as session:
        with pytest.raises(StaleConfiguration):
            await service.stage_in_session(session, target, command)


async def test_only_explicit_settings_replacement_runs_normal_validation(
    catalog_database: Database, service: BindingBatchService, command: BindingBatch,
) -> None:
    omitted = replace(command, configuration=KeepSettings.UNCHANGED, supplied=command.supplied - {"configuration"})
    empty = replace(command, configuration={})
    calls: list[SavedConfiguration] = []

    async def reject(connector: UUID, revision: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        assert (connector, revision) == (command.connector_id, command.expected_active_revision_id)
        calls.append(settings)
        return ConnectorConfigurationCheckResult(valid=False)

    async with catalog_database.read_session() as session:
        async def prepare(batch: BindingBatch) -> PreparedBindingBatch:
            return await service.prepare_in_session(session, batch, interaction_id=_INTERACTION, issuer="issuer", subject="subject")

        with pytest.raises(RejectedSettings):
            await prepare(replace(command, configuration={"unknown": "invalid"}))
        unchanged, replacement = await prepare(omitted), await prepare(empty)
        with pytest.raises(BindingBatchMismatch):
            service.require_match(unchanged, empty, interaction_id=_INTERACTION, issuer="issuer", subject="subject")
        retained = await service.stage_in_session(session, unchanged, omitted)
        cleared = await service.stage_in_session(session, replacement, empty)
    await service.validate(retained, reject)
    assert not calls
    with pytest.raises(ConfigurationInvalid):
        await service.validate(cleared, reject)
    assert calls == [SavedConfiguration({})]
